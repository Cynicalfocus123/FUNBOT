"""URL resolver.

Turns whatever an operator pastes into a canonical, validated target:
platform, resource kind, platform id and a shareable URL.

Responsibilities
----------------
* Accept full URLs, scheme-less URLs and pasted text that contains a URL.
* Normalise hosts, drop tracking parameters and fragments.
* Expand known short-link hosts (``vm.tiktok.com``, ``t.co``, ``fb.watch`` ...)
  by following redirects — never by fetching arbitrary user-supplied hosts
  (that would be an SSRF primitive).
* Reject anything the delivery layer could not act on.

The resolver is intentionally synchronous for the parsing half
(:func:`UrlResolver.parse`) so it can be unit-tested and reused without an
event loop; only short-link expansion is async.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import Callable
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

import httpx

from .config import Settings
from .models import Platform, ResolvedTarget, TargetKind

# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class UnresolvableTarget(ValueError):
    """Raised when a link cannot be mapped to a known platform resource."""


# --------------------------------------------------------------------------- #
# Host / path tables
# --------------------------------------------------------------------------- #

_PLATFORM_DOMAINS: tuple[tuple[Platform, tuple[str, ...]], ...] = (
    (Platform.INSTAGRAM, ("instagram.com", "instagr.am")),
    (Platform.TIKTOK, ("tiktok.com",)),
    (Platform.YOUTUBE, ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    (Platform.TWITTER, ("twitter.com", "x.com")),
    (Platform.FACEBOOK, ("facebook.com", "fb.com", "fb.watch")),
    (Platform.SNAPCHAT, ("snapchat.com",)),
)

# Hosts we are willing to follow redirects from. Everything else is parsed
# directly; fetching arbitrary hosts on behalf of a caller is not acceptable.
_SHORTENER_HOSTS: frozenset[str] = frozenset(
    {
        "vm.tiktok.com",
        "vt.tiktok.com",
        "t.co",
        "bit.ly",
        "tinyurl.com",
        "buff.ly",
        "ow.ly",
        "shorturl.at",
        "fb.watch",
        "instagr.am",
        "l.instagram.com",
        "rebrand.ly",
        "cutt.ly",
    }
)

# Platforms whose own /share/ style links need a redirect hop to resolve.
_PATH_EXPANSION_PREFIXES: tuple[tuple[Platform, str], ...] = (
    (Platform.FACEBOOK, "/share/"),
    (Platform.INSTAGRAM, "/share/"),
    (Platform.TIKTOK, "/t/"),
    (Platform.YOUTUBE, "/redirect"),
)

_IG_RESERVED = frozenset(
    {
        "p", "reel", "reels", "tv", "stories", "explore", "accounts", "about",
        "legal", "directory", "developer", "api", "web", "challenge", "emoji",
        "ar", "s", "static", "share", "press", "download", "your_activity",
    }
)

_IG_SHORTCODE = re.compile(r"^[A-Za-z0-9_-]{5,64}$")
_IG_USERNAME = re.compile(r"^[A-Za-z0-9._]{1,30}$")

_TT_USERNAME = re.compile(r"^[A-Za-z0-9._]{1,24}$")
_TT_VIDEO_ID = re.compile(r"^\d{6,25}$")

_YT_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_YT_HANDLE = re.compile(r"^@[A-Za-z0-9._-]{3,30}$")

_X_USERNAME = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_X_STATUS_ID = re.compile(r"^\d{1,25}$")
_X_RESERVED = frozenset(
    {
        "home", "explore", "notifications", "messages", "i", "search",
        "settings", "compose", "login", "logout", "signup", "tos", "privacy",
        "rules", "help", "about", "download", "account", "intent", "share",
        "hashtag", "widgets", "following", "followers", "lists", "bookmarks",
        "jobs", "premium", "communities",
    }
)

_FB_ID = re.compile(r"^\d{1,30}$")
_FB_SLUG = re.compile(r"^[A-Za-z0-9.\-]{2,100}$")
_FB_RESERVED = frozenset(
    {
        "login", "login.php", "watch", "marketplace", "groups", "events",
        "share", "photo.php", "story.php", "permalink.php", "recover", "help",
        "privacy", "policies", "business", "ads", "gaming", "reel", "reels",
        "stories", "fundraisers", "settings", "home.php", "messages",
    }
)

_SC_USERNAME = re.compile(r"^[A-Za-z0-9._-]{1,30}$")

_TRACKING_PARAMS = frozenset(
    {
        "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
        "utm_id", "utm_name", "fbclid", "gclid", "igshid", "igsh", "si",
        "ref", "ref_src", "ref_url", "mibextid", "app", "lang", "feature",
        "_ga", "_gl", "is_from_webapp", "sender_device", "web_id",
    }
)

_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_BARE_DOMAIN = re.compile(
    r"(?:^|\s)((?:[A-Za-z0-9-]+\.)*"
    r"(?:instagram\.com|instagr\.am|tiktok\.com|youtube\.com|youtu\.be|"
    r"youtube-nocookie\.com|twitter\.com|x\.com|facebook\.com|fb\.com|fb\.watch|"
    r"snapchat\.com)"
    r"/[^\s<>\"'`]*)\b",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def detect_platform(host: str) -> Platform | None:
    """Map a hostname to a platform, or ``None`` if unknown."""
    host = host.lower().rstrip(".")
    for platform, domains in _PLATFORM_DOMAINS:
        for domain in domains:
            if _host_matches(host, domain):
                return platform
    return None


def _normalise_host(host: str) -> str:
    host = host.strip().lower().rstrip(".")
    try:
        # Handle unicode hosts (e.g. a look-alike domain) deterministically.
        host.encode("ascii")
    except UnicodeEncodeError:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:  # pragma: no cover - malformed input
            raise UnresolvableTarget(f"invalid host: {host!r}") from exc
    return host


def _strip_mobile(host: str) -> str:
    for prefix in ("www.", "m.", "mobile.", "web.", "l.", "amp."):
        if host.startswith(prefix):
            return host[len(prefix):]
    return host


def _clean_query(query: str) -> str:
    """Drop tracking parameters while keeping identifiers (v=, list=, id=)."""
    if not query:
        return ""
    kept: list[tuple[str, str]] = []
    for part in query.split("&"):
        if not part:
            continue
        key = part.split("=", 1)[0]
        if key.lower() in _TRACKING_PARAMS:
            continue
        kept.append((key, part.split("=", 1)[1] if "=" in part else ""))
    return "&".join(f"{k}={v}" if v else k for k, v in kept)


def _canonical(host: str, path: str, query: str = "") -> str:
    path = re.sub(r"/{2,}", "/", path) or "/"
    return urlunsplit(("https", host, path, query, ""))


def _extract_candidate(raw: str) -> str:
    """Pull the first usable URL out of arbitrary pasted text."""
    text = raw.strip()
    match = _URL_IN_TEXT.search(text)
    if match:
        # Trailing punctuation is almost always sentence noise, not part of the URL.
        return match.group(0).rstrip(".,;:!?)]}\"'")
    match = _BARE_DOMAIN.search(text)
    if match:
        return match.group(1).rstrip(".,;:!?)]}\"'")
    return text


def _ensure_scheme(candidate: str, platform_hint: Platform | None = None) -> str:
    if re.match(r"^[a-z][a-z0-9+.-]*://", candidate, re.IGNORECASE):
        scheme = candidate.split("://", 1)[0].lower()
        if scheme not in ("http", "https"):
            raise UnresolvableTarget(f"unsupported scheme: {scheme}")
        return candidate
    if candidate.startswith("//"):
        return "https:" + candidate
    if "." in candidate.split("/", 1)[0]:
        return "https://" + candidate
    if platform_hint is not None:
        raise UnresolvableTarget(
            "paste the full profile, post or video link, e.g. "
            "https://www.tiktok.com/@user/video/123"
        )
    raise UnresolvableTarget(f"not a link: {candidate!r}")


def _query_map(parts) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}


# --------------------------------------------------------------------------- #
# Resolver
# --------------------------------------------------------------------------- #


class UrlResolver:
    """Parse and validate links for the supported platforms."""

    def __init__(
        self,
        settings: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        host_guard: Callable[[str], bool] | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self._transport = transport  # injectable for tests
        self._host_guard = host_guard or _is_public_host

    # -- public API --------------------------------------------------------
    async def resolve(self, raw: str) -> ResolvedTarget:
        """Full pipeline: extract, normalise, expand short links, parse."""
        if not raw or not raw.strip():
            raise UnresolvableTarget("empty target")
        candidate = _ensure_scheme(_extract_candidate(raw))
        parts = urlsplit(candidate)

        host = _normalise_host(parts.hostname or "")
        if not host:
            raise UnresolvableTarget("link has no host")

        if self._should_expand(host, parts.path):
            candidate = await self._expand(candidate)
            parts = urlsplit(candidate)
            host = _normalise_host(parts.hostname or "")

        target = self.parse(candidate)
        target.raw_url = raw.strip()
        return target

    def parse(self, url: str) -> ResolvedTarget:
        """Parse an (already expanded) URL without any network access."""
        if not url or not url.strip():
            raise UnresolvableTarget("empty target")
        candidate = _ensure_scheme(_extract_candidate(url))
        parts = urlsplit(candidate)

        if parts.username or parts.password:
            raise UnresolvableTarget("credentials in URL are not accepted")

        host = _normalise_host(parts.hostname or "")
        if not host:
            raise UnresolvableTarget("link has no host")

        base_host = _strip_mobile(host)
        platform = detect_platform(base_host)
        if platform is Platform.FACEBOOK and base_host == "fb.watch":
            raise UnresolvableTarget("fb.watch links must be expanded; enable URL expansion")
        if platform is None:
            raise UnresolvableTarget(f"unsupported platform: {host}")

        path = re.sub(r"/{2,}", "/", parts.path or "/")
        query = _query_map(parts)

        try:
            return self._dispatch(platform, base_host, path, query)
        except UnresolvableTarget:
            raise
        except Exception as exc:  # defensive: never leak a parser traceback to the API
            raise UnresolvableTarget(f"could not parse {url!r}: {exc}") from exc

    # -- expansion ---------------------------------------------------------
    def _should_expand(self, host: str, path: str) -> bool:
        if not self.settings.allow_url_expansion:
            return False
        if host in _SHORTENER_HOSTS or _strip_mobile(host) in _SHORTENER_HOSTS:
            return True
        base_host = _strip_mobile(host)
        for platform, prefix in _PATH_EXPANSION_PREFIXES:
            if detect_platform(base_host) is platform and path.startswith(prefix):
                return True
        return False

    async def _expand(self, url: str) -> str:
        """Follow redirects up to ``max_redirect_hops``, validating each hop.

        Each hop is checked against the same allowlist rules before being
        fetched, so a redirect cannot bounce us onto an internal address.
        """
        timeout = self.settings.url_expansion_timeout_seconds
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml",
        }
        current = url
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=timeout,
            follow_redirects=False,
            headers=headers,
        ) as client:
            for _ in range(self.settings.max_redirect_hops):
                parts = urlsplit(current)
                host = _normalise_host(parts.hostname or "")
                if parts.scheme not in ("http", "https"):
                    raise UnresolvableTarget("redirected to a non-http URL")
                if parts.port and parts.port not in (80, 443):
                    raise UnresolvableTarget("redirected to a non-standard port")
                if not self._host_guard(host):
                    raise UnresolvableTarget("redirect target is not a public address")

                # Streaming keeps us from downloading bodies we do not need.
                async with client.stream("GET", current) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            break
                        current = urljoin(current, location)
                        # Stop as soon as the chain reaches a real platform URL;
                        # there is no reason to fetch the destination page.
                        next_parts = urlsplit(current)
                        next_host = _normalise_host(next_parts.hostname or "")
                        if not next_host or not self._should_expand(
                            next_host, next_parts.path
                        ):
                            break
                        continue
                    if response.status_code == 200:
                        break
                    raise UnresolvableTarget(
                        f"short link returned HTTP {response.status_code}"
                    )
            else:
                raise UnresolvableTarget("too many redirects while expanding link")

        if self._should_expand(_normalise_host(urlsplit(current).hostname or ""),
                               urlsplit(current).path):
            raise UnresolvableTarget("short link could not be expanded to a platform URL")
        return current

    # -- per-platform dispatch --------------------------------------------
    def _dispatch(
        self,
        platform: Platform,
        host: str,
        path: str,
        query: dict[str, str],
    ) -> ResolvedTarget:
        if platform is Platform.INSTAGRAM:
            return self._instagram(host, path, query)
        if platform is Platform.TIKTOK:
            return self._tiktok(host, path, query)
        if platform is Platform.YOUTUBE:
            return self._youtube(host, path, query)
        if platform is Platform.TWITTER:
            return self._twitter(host, path, query)
        if platform is Platform.SNAPCHAT:
            return self._snapchat(host, path, query)
        return self._facebook(host, path, query)

    # Instagram -----------------------------------------------------------
    def _instagram(self, host: str, path: str, query: dict[str, str]) -> ResolvedTarget:
        if host == "instagr.am":
            raise UnresolvableTarget("instagr.am short links must be expanded")
        path = path.rstrip("/")

        match = re.match(r"^/(p|reel|reels|tv)/([^/]+)$", path)
        if match:
            kind_segment, code = match.group(1), match.group(2)
            if not _IG_SHORTCODE.match(code):
                raise UnresolvableTarget("invalid Instagram shortcode")
            kind = TargetKind.POST
            prefix = "reel" if kind_segment in ("reel", "reels") else (
                "tv" if kind_segment == "tv" else "p"
            )
            return ResolvedTarget(
                platform=Platform.INSTAGRAM,
                kind=kind,
                platform_id=code,
                canonical_url=_canonical(f"www.instagram.com", f"/{prefix}/{code}/"),
                raw_url="",
                extra={"format": kind_segment},
            )

        match = re.match(r"^/stories/([^/]+)/(\d+)$", path)
        if match:
            username, media_id = match.group(1), match.group(2)
            return ResolvedTarget(
                platform=Platform.INSTAGRAM,
                kind=TargetKind.STORY,
                platform_id=f"{username}:{media_id}",
                canonical_url=_canonical(
                    "www.instagram.com", f"/stories/{username}/{media_id}/"
                ),
                raw_url="",
                username=username.lower(),
                extra={"media_id": media_id},
            )

        match = re.match(r"^/([^/]+)/?$", path)
        if match:
            username = match.group(1)
            if username.lower() in _IG_RESERVED or not _IG_USERNAME.match(username):
                raise UnresolvableTarget(f"unsupported Instagram path: {path}")
            if query.get("hl"):
                pass
            return ResolvedTarget(
                platform=Platform.INSTAGRAM,
                kind=TargetKind.PROFILE,
                platform_id=username.lower(),
                canonical_url=_canonical(
                    "www.instagram.com", f"/{username.lower()}/"
                ),
                raw_url="",
                username=username.lower(),
            )

        raise UnresolvableTarget(f"unrecognised Instagram URL path: {path}")

    # TikTok --------------------------------------------------------------
    def _tiktok(self, host: str, path: str, query: dict[str, str]) -> ResolvedTarget:
        path = path.rstrip("/")

        match = re.match(r"^/@([^/]+)/video/(\d+)$", path)
        if match:
            username, video_id = match.group(1), match.group(2)
            if not _TT_USERNAME.match(username) or not _TT_VIDEO_ID.match(video_id):
                raise UnresolvableTarget("invalid TikTok video URL")
            return ResolvedTarget(
                platform=Platform.TIKTOK,
                kind=TargetKind.VIDEO,
                platform_id=video_id,
                canonical_url=_canonical(
                    "www.tiktok.com", f"/@{username}/video/{video_id}"
                ),
                raw_url="",
                username=username.lower(),
            )

        match = re.match(r"^/@([^/]+)$", path)
        if match:
            username = match.group(1)
            if not _TT_USERNAME.match(username):
                raise UnresolvableTarget("invalid TikTok username")
            return ResolvedTarget(
                platform=Platform.TIKTOK,
                kind=TargetKind.PROFILE,
                platform_id=username.lower(),
                canonical_url=_canonical("www.tiktok.com", f"/@{username.lower()}"),
                raw_url="",
                username=username.lower(),
            )

        # Legacy numeric links: /v/123.html or /video/123
        match = re.match(r"^/(?:v|video)/(\d+)(?:\.html)?$", path)
        if match:
            video_id = match.group(1)
            return ResolvedTarget(
                platform=Platform.TIKTOK,
                kind=TargetKind.VIDEO,
                platform_id=video_id,
                canonical_url=_canonical("www.tiktok.com", f"/v/{video_id}.html"),
                raw_url="",
                extra={"legacy": True},
            )

        if host in ("vm.tiktok.com", "vt.tiktok.com"):
            raise UnresolvableTarget("TikTok short link must be expanded")

        raise UnresolvableTarget(f"unrecognised TikTok URL path: {path}")

    # YouTube -------------------------------------------------------------
    def _youtube(self, host: str, path: str, query: dict[str, str]) -> ResolvedTarget:
        path = path.rstrip("/")

        video_id: str | None = None
        if host == "youtu.be":
            match = re.match(r"^/([A-Za-z0-9_-]{11})$", path)
            if match:
                video_id = match.group(1)
        elif path == "/watch":
            video_id = query.get("v")
        else:
            match = re.match(r"^/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{11})$", path)
            if match:
                video_id = match.group(1)

        if video_id:
            if not _YT_VIDEO_ID.match(video_id):
                raise UnresolvableTarget("invalid YouTube video id")
            return ResolvedTarget(
                platform=Platform.YOUTUBE,
                kind=TargetKind.VIDEO,
                platform_id=video_id,
                canonical_url=_canonical("www.youtube.com", "/watch", f"v={video_id}"),
                raw_url="",
            )

        if path == "/playlist" and query.get("list"):
            list_id = query["list"]
            if not re.match(r"^[A-Za-z0-9_-]{10,64}$", list_id):
                raise UnresolvableTarget("invalid YouTube playlist id")
            return ResolvedTarget(
                platform=Platform.YOUTUBE,
                kind=TargetKind.PLAYLIST,
                platform_id=list_id,
                canonical_url=_canonical("www.youtube.com", "/playlist", f"list={list_id}"),
                raw_url="",
            )

        match = re.match(r"^/channel/(UC[A-Za-z0-9_-]{22})$", path)
        if match:
            channel_id = match.group(1)
            return ResolvedTarget(
                platform=Platform.YOUTUBE,
                kind=TargetKind.CHANNEL,
                platform_id=channel_id,
                canonical_url=_canonical("www.youtube.com", f"/channel/{channel_id}"),
                raw_url="",
            )

        match = re.match(r"^/@([A-Za-z0-9._-]{3,30})/?$", path)
        if match:
            handle = match.group(1)
            return ResolvedTarget(
                platform=Platform.YOUTUBE,
                kind=TargetKind.CHANNEL,
                platform_id=f"@{handle}",
                canonical_url=_canonical("www.youtube.com", f"/@{handle}"),
                raw_url="",
                username=handle.lower(),
                extra={"id_type": "handle"},
            )

        match = re.match(r"^/(?:c|user)/([A-Za-z0-9._-]{1,100})$", path)
        if match:
            name = match.group(1)
            return ResolvedTarget(
                platform=Platform.YOUTUBE,
                kind=TargetKind.CHANNEL,
                platform_id=name,
                canonical_url=_canonical("www.youtube.com", path),
                raw_url="",
                username=name.lower(),
                extra={"id_type": "custom"},
            )

        raise UnresolvableTarget(f"unrecognised YouTube URL path: {path}")

    # X / Twitter ---------------------------------------------------------
    def _twitter(self, host: str, path: str, query: dict[str, str]) -> ResolvedTarget:
        path = path.rstrip("/")

        match = re.match(r"^/([A-Za-z0-9_]{1,15})/status(?:es)?/(\d+)$", path)
        if match:
            username, status_id = match.group(1), match.group(2)
            if not _X_STATUS_ID.match(status_id):
                raise UnresolvableTarget("invalid status id")
            return ResolvedTarget(
                platform=Platform.TWITTER,
                kind=TargetKind.POST,
                platform_id=status_id,
                canonical_url=_canonical(
                    "x.com", f"/{username}/status/{status_id}"
                ),
                raw_url="",
                username=username.lower(),
            )

        match = re.match(r"^/i/(?:web/)?status/(\d+)$", path)
        if match:
            status_id = match.group(1)
            return ResolvedTarget(
                platform=Platform.TWITTER,
                kind=TargetKind.POST,
                platform_id=status_id,
                canonical_url=_canonical("x.com", f"/i/status/{status_id}"),
                raw_url="",
                extra={"compact_form": True},
            )

        match = re.match(r"^/([A-Za-z0-9_]{1,15})$", path)
        if match:
            username = match.group(1)
            if username.lower() in _X_RESERVED:
                raise UnresolvableTarget(f"unsupported X path: {path}")
            return ResolvedTarget(
                platform=Platform.TWITTER,
                kind=TargetKind.PROFILE,
                platform_id=username.lower(),
                canonical_url=_canonical("x.com", f"/{username}"),
                raw_url="",
                username=username.lower(),
            )

        raise UnresolvableTarget(f"unrecognised X / Twitter URL path: {path}")

    # Facebook ------------------------------------------------------------
    def _facebook(self, host: str, path: str, query: dict[str, str]) -> ResolvedTarget:
        path = path.rstrip("/")
        if host == "fb.watch":
            raise UnresolvableTarget("fb.watch links must be expanded")

        match = re.match(r"^/([^/]+)/posts/(\d+)$", path)
        if match:
            page, post_id = match.group(1), match.group(2)
            return ResolvedTarget(
                platform=Platform.FACEBOOK,
                kind=TargetKind.POST,
                platform_id=post_id,
                canonical_url=_canonical("www.facebook.com", f"/{page}/posts/{post_id}"),
                raw_url="",
                username=page.lower(),
                extra={"page": page},
            )

        if path in ("/permalink.php", "/story.php") and query.get("story_fbid"):
            story = query["story_fbid"]
            owner = query.get("id", "")
            return ResolvedTarget(
                platform=Platform.FACEBOOK,
                kind=TargetKind.POST,
                platform_id=story,
                canonical_url=_canonical(
                    "www.facebook.com",
                    "/permalink.php",
                    f"story_fbid={story}&id={owner}" if owner else f"story_fbid={story}",
                ),
                raw_url="",
                extra={"owner_id": owner} if owner else {},
            )

        if path == "/photo.php" and query.get("fbid"):
            fbid = query["fbid"]
            return ResolvedTarget(
                platform=Platform.FACEBOOK,
                kind=TargetKind.POST,
                platform_id=fbid,
                canonical_url=_canonical("www.facebook.com", "/photo.php", f"fbid={fbid}"),
                raw_url="",
                extra={"format": "photo"},
            )

        match = re.match(r"^/groups/(\d+)(?:/posts/(\d+))?$", path)
        if match:
            group_id, post_id = match.group(1), match.group(2)
            if post_id:
                return ResolvedTarget(
                    platform=Platform.FACEBOOK,
                    kind=TargetKind.GROUP_POST,
                    platform_id=post_id,
                    canonical_url=_canonical(
                        "www.facebook.com", f"/groups/{group_id}/posts/{post_id}"
                    ),
                    raw_url="",
                    extra={"group_id": group_id},
                )
            return ResolvedTarget(
                platform=Platform.FACEBOOK,
                kind=TargetKind.GROUP,
                platform_id=group_id,
                canonical_url=_canonical("www.facebook.com", f"/groups/{group_id}"),
                raw_url="",
            )

        match = re.match(r"^/([^/]+)/videos/(\d+)$", path)
        if match:
            page, video_id = match.group(1), match.group(2)
            return ResolvedTarget(
                platform=Platform.FACEBOOK,
                kind=TargetKind.VIDEO,
                platform_id=video_id,
                canonical_url=_canonical(
                    "www.facebook.com", f"/{page}/videos/{video_id}"
                ),
                raw_url="",
                username=page.lower(),
            )

        if path == "/watch" and query.get("v"):
            video_id = query["v"]
            return ResolvedTarget(
                platform=Platform.FACEBOOK,
                kind=TargetKind.VIDEO,
                platform_id=video_id,
                canonical_url=_canonical("www.facebook.com", "/watch", f"v={video_id}"),
                raw_url="",
            )

        if path == "/profile.php" and query.get("id"):
            profile_id = query["id"]
            return ResolvedTarget(
                platform=Platform.FACEBOOK,
                kind=TargetKind.PROFILE,
                platform_id=profile_id,
                canonical_url=_canonical("www.facebook.com", "/profile.php", f"id={profile_id}"),
                raw_url="",
                extra={"id_type": "numeric"},
            )

        match = re.match(r"^/([A-Za-z0-9.\-]{2,100})/?$", path)
        if match:
            slug = match.group(1)
            if slug.lower() in _FB_RESERVED:
                raise UnresolvableTarget(f"unsupported Facebook path: {path}")
            return ResolvedTarget(
                platform=Platform.FACEBOOK,
                kind=TargetKind.PROFILE,
                platform_id=slug,
                canonical_url=_canonical("www.facebook.com", f"/{slug}"),
                raw_url="",
                username=slug.lower(),
                extra={"id_type": "numeric"} if _FB_ID.match(slug) else {},
            )

        raise UnresolvableTarget(f"unrecognised Facebook URL path: {path}")

    # Snapchat -----------------------------------------------------------
    def _snapchat(self, host: str, path: str, query: dict[str, str]) -> ResolvedTarget:
        path = path.rstrip("/")
        match = re.match(r"^/(?:discover|add)/([^/]+)$", path)
        if match is None:
            # Legacy share links: snapchat.com/+username.
            match = re.match(r"^/\+([^/]+)$", path)
        if match is None:
            raise UnresolvableTarget(f"unrecognised Snapchat URL path: {path}")
        username = match.group(1)
        if not _SC_USERNAME.match(username):
            raise UnresolvableTarget("invalid Snapchat username")
        username = username.lower()
        return ResolvedTarget(
            platform=Platform.SNAPCHAT,
            kind=TargetKind.PROFILE,
            platform_id=username,
            canonical_url=_canonical("www.snapchat.com", f"/add/{username}"),
            raw_url="",
            username=username,
        )


# --------------------------------------------------------------------------- #
# Network safety
# --------------------------------------------------------------------------- #


def _is_public_host(host: str) -> bool:
    """Reject loopback, link-local, private and reserved addresses.

    Resolution failures are treated as unsafe: we only expand links whose
    destination we can positively identify as public.
    """
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


def is_public_host(host: str) -> bool:
    """Public form of the SSRF guard, reused by provider HTTP clients."""
    return _is_public_host(host)
