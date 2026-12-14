"""Resolver unit tests (no network: expansion uses a mocked transport)."""

from __future__ import annotations

import unittest

import httpx

from app.config import Settings
from app.models import Platform, TargetKind
from app.urlresolver import UnresolvableTarget, UrlResolver


def _settings(**overrides) -> Settings:
    base = dict(allow_url_expansion=False)
    base.update(overrides)
    return Settings(**base)


class ParseTableTests(unittest.TestCase):
    """Parsing is pure, so a table-driven test gives the best coverage."""

    CASES = [
        # url, platform, kind, platform_id
        ("https://www.instagram.com/p/CabcDEF1234/", Platform.INSTAGRAM, TargetKind.POST, "CabcDEF1234"),
        ("https://instagram.com/reel/Cxyz098765/", Platform.INSTAGRAM, TargetKind.POST, "Cxyz098765"),
        ("https://www.instagram.com/Some.User_1/", Platform.INSTAGRAM, TargetKind.PROFILE, "some.user_1"),
        ("https://www.tiktok.com/@creator/video/7301234567890123456", Platform.TIKTOK, TargetKind.VIDEO, "7301234567890123456"),
        ("https://tiktok.com/@creator", Platform.TIKTOK, TargetKind.PROFILE, "creator"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s", Platform.YOUTUBE, TargetKind.VIDEO, "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ", Platform.YOUTUBE, TargetKind.VIDEO, "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ", Platform.YOUTUBE, TargetKind.VIDEO, "dQw4w9WgXcQ"),
        ("https://www.youtube.com/@mkbhd", Platform.YOUTUBE, TargetKind.CHANNEL, "@mkbhd"),
        ("https://www.youtube.com/channel/UCBJycsmduvYEL83R_U4JriQ", Platform.YOUTUBE, TargetKind.CHANNEL, "UCBJycsmduvYEL83R_U4JriQ"),
        ("https://www.youtube.com/playlist?list=PLabc1234567", Platform.YOUTUBE, TargetKind.PLAYLIST, "PLabc1234567"),
        ("https://x.com/jack/status/20", Platform.TWITTER, TargetKind.POST, "20"),
        ("https://twitter.com/jack", Platform.TWITTER, TargetKind.PROFILE, "jack"),
        ("https://x.com/i/status/20", Platform.TWITTER, TargetKind.POST, "20"),
        ("https://www.facebook.com/zuck/posts/1010", Platform.FACEBOOK, TargetKind.POST, "1010"),
        ("https://www.facebook.com/permalink.php?story_fbid=123&id=456", Platform.FACEBOOK, TargetKind.POST, "123"),
        ("https://www.facebook.com/groups/789/posts/101112", Platform.FACEBOOK, TargetKind.GROUP_POST, "101112"),
        ("https://www.facebook.com/profile.php?id=100001", Platform.FACEBOOK, TargetKind.PROFILE, "100001"),
        ("https://www.facebook.com/somepage", Platform.FACEBOOK, TargetKind.PROFILE, "somepage"),
        ("https://www.snapchat.com/add/Some.User", Platform.SNAPCHAT, TargetKind.PROFILE, "some.user"),
        ("https://www.snapchat.com/discover/Creator_1", Platform.SNAPCHAT, TargetKind.PROFILE, "creator_1"),
        ("https://snapchat.com/+Legacy.Name", Platform.SNAPCHAT, TargetKind.PROFILE, "legacy.name"),
        # scheme-less and pasted-text forms
        ("instagram.com/p/CabcDEF1234", Platform.INSTAGRAM, TargetKind.POST, "CabcDEF1234"),
        ("look at this: https://youtu.be/dQw4w9WgXcQ!", Platform.YOUTUBE, TargetKind.VIDEO, "dQw4w9WgXcQ"),
        ("m.facebook.com/zuck/posts/1010?ref=page_internal", Platform.FACEBOOK, TargetKind.POST, "1010"),
        ("www.tiktok.com/@creator/video/7301234567890123456?is_from_webapp=1&lang=en", Platform.TIKTOK, TargetKind.VIDEO, "7301234567890123456"),
        ("snapchat.com/add/BareUser", Platform.SNAPCHAT, TargetKind.PROFILE, "bareuser"),
    ]

    def setUp(self) -> None:
        self.resolver = UrlResolver(_settings())

    def test_table(self) -> None:
        for url, platform, kind, expected_id in self.CASES:
            with self.subTest(url=url):
                target = self.resolver.parse(url)
                self.assertIs(target.platform, platform)
                self.assertIs(target.kind, kind)
                self.assertEqual(target.platform_id, expected_id)
                self.assertTrue(target.canonical_url.startswith("https://"))

    def test_canonical_url_is_clean(self) -> None:
        target = self.resolver.parse(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&utm_source=x&feature=share&t=10"
        )
        self.assertEqual(target.canonical_url, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_snapchat_canonical_and_username(self) -> None:
        target = self.resolver.parse(
            "https://www.snapchat.com/discover/Some.User?share_id=1"
        )
        self.assertEqual(target.canonical_url, "https://www.snapchat.com/add/some.user")
        self.assertEqual(target.username, "some.user")

    def test_rejects_bad_input(self) -> None:
        for bad in [
            "",
            "   ",
            "@justahandle",
            "https://example.com/p/abc",
            "ftp://instagram.com/p/abc",
            "https://user:pass@instagram.com/p/abc",
            "https://www.instagram.com/explore/",
            "https://www.snapchat.com/",
        ]:
            with self.subTest(bad=bad):
                with self.assertRaises(UnresolvableTarget):
                    self.resolver.parse(bad)

    def test_group_without_post(self) -> None:
        target = self.resolver.parse("https://www.facebook.com/groups/789")
        self.assertIs(target.kind, TargetKind.GROUP)
        self.assertEqual(target.platform_id, "789")


class ExpansionTests(unittest.IsolatedAsyncioTestCase):
    """Short-link expansion with an injected transport and host guard."""

    def _resolver(self, handler) -> UrlResolver:
        settings = Settings(
            allow_url_expansion=True,
            max_redirect_hops=5,
            url_expansion_timeout_seconds=5,
        )
        return UrlResolver(
            settings,
            transport=httpx.MockTransport(handler),
            host_guard=lambda host: host != "127.0.0.1",
        )

    async def test_short_link_follows_redirect(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "vm.tiktok.com":
                return httpx.Response(
                    301,
                    headers={"location": "https://www.tiktok.com/@creator/video/7301234567890123456?lang=en"},
                )
            raise AssertionError(f"unexpected hop: {request.url}")

        target = await self._resolver(handler).resolve("https://vm.tiktok.com/ZMabc123/")
        self.assertIs(target.platform, Platform.TIKTOK)
        self.assertEqual(target.platform_id, "7301234567890123456")

    async def test_redirect_loop_is_bounded(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": str(request.url)})

        with self.assertRaises(UnresolvableTarget):
            await self._resolver(handler).resolve("https://vm.tiktok.com/loop/")

    async def test_redirect_to_private_address_is_refused(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8080/admin"})

        with self.assertRaises(UnresolvableTarget):
            await self._resolver(handler).resolve("https://t.co/abcdef")

    async def test_expansion_disabled_keeps_link_unresolved(self) -> None:
        resolver = UrlResolver(_settings(allow_url_expansion=False))
        with self.assertRaises(UnresolvableTarget):
            await resolver.resolve("https://vm.tiktok.com/ZMabc123/")


if __name__ == "__main__":
    unittest.main()
