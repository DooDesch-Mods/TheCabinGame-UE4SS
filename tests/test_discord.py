"""Check announcement boundaries without Discord credentials or publication."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("discord_release", Path(__file__).resolve().parents[1] / "tools/announce-release.py")
discord = importlib.util.module_from_spec(spec)
spec.loader.exec_module(discord)

class Announcement(unittest.TestCase):
    def test_send_without_release_tag_stops_before_network(self):
        with patch.dict(os.environ, {"RELEASE_TAG": "", "SEND_ANNOUNCEMENT": "true"}), patch.object(discord, "request_json") as request:
            with self.assertRaisesRegex(ValueError, "published release tag"):
                discord.run()
            request.assert_not_called()

    def test_draft_cannot_be_announced(self):
        with self.assertRaisesRegex(ValueError, "not published"):
            discord.build_payload({"draft": True}, "Test", "Summary", "https://example.test", "https://example.test/icon.png", "https://www.nexusmods.com/thecabingame/mods/4", "DooDesch-Mods/Test")

    def test_pre_release_and_mentions(self):
        payload = discord.build_payload({"draft": False, "published_at": "2026-10-11", "prerelease": True, "tag_name": "v0.1.2", "html_url": "https://example.test/release"}, "Test", "Summary", "https://example.test/support", "https://example.test/icon.png", "https://www.nexusmods.com/thecabingame/mods/4", "DooDesch-Mods/Test")
        self.assertIn("pre-release", payload["embeds"][0]["title"])
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(payload["embeds"][0]["thumbnail"]["url"], "https://example.test/icon.png")

    def test_missing_thumbnail_stops_before_send(self):
        release = {"draft": False, "published_at": "2026-10-11"}
        with self.assertRaisesRegex(ValueError, "thumbnail requires"):
            discord.build_payload(release, "Test", "Summary", "https://example.test/support", "", "https://www.nexusmods.com/thecabingame/mods/4", "DooDesch-Mods/Test")

    def test_wrong_channel_stops_before_send(self):
        with patch.object(discord, "request_json", return_value={"channel_id": "wrong"}) as request:
            with self.assertRaisesRegex(ValueError, "destination mismatch"):
                discord.announce("https://discord.com/api/webhooks/123/test", "456", {}, True, {})
            self.assertEqual(request.call_count, 1)

    def test_manual_check_never_posts(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as temporary:
            previous = os.getcwd()
            try:
                os.chdir(temporary)
                with patch.object(discord, "request_json", return_value={"channel_id": "456"}) as request:
                    result = discord.announce("https://discord.com/api/webhooks/123/test/github", "456", {}, False, {})
                    self.assertEqual(result["status"], "checked")
                    self.assertEqual(request.call_count, 1)
            finally:
                os.chdir(previous)

    def test_sent_message_is_read_back(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as temporary:
            previous = os.getcwd()
            try:
                os.chdir(temporary)
                responses = [{"channel_id": "456", "guild_id": "789"}, {"channel_id": "456", "id": "1000"}, {"channel_id": "456", "id": "1000"}]
                with patch.object(discord, "request_json", side_effect=responses) as request:
                    result = discord.announce("https://discord.com/api/webhooks/123/test", "456", {}, True, {})
                    self.assertEqual(result["status"], "confirmed")
                    self.assertEqual(request.call_args.args[0], "https://discord.com/api/webhooks/123/test/messages/1000")
            finally:
                os.chdir(previous)

    def test_card_has_links_and_footer(self):
        release = {"draft": False, "published_at": "2026-12-09", "prerelease": False, "tag_name": "v1.0.0", "html_url": "https://example.test/release"}
        embed = discord.build_payload(release, "Test", "### Fixed\n- A fix.", "https://example.test/support", "https://example.test/icon.png", "https://www.nexusmods.com/thecabingame/mods/4", "DooDesch-Mods/TheCabinGame-Test")["embeds"][0]
        self.assertEqual(embed["description"], "### Fixed\n- A fix.")
        self.assertEqual(embed["fields"][0]["value"], "[Nexus](https://www.nexusmods.com/thecabingame/mods/4) · [GitHub](https://example.test/release)")
        self.assertEqual(embed["footer"]["text"], "The Cabin Game · TheCabinGame-Test")

    def test_wrong_nexus_link_stops_before_send(self):
        release = {"draft": False, "published_at": "2026-12-09", "prerelease": False, "tag_name": "v1.0.0", "html_url": "https://example.test/release"}
        with self.assertRaisesRegex(ValueError, "Nexus link"):
            discord.build_payload(release, "Test", "x", "https://example.test/support", "https://example.test/icon.png", "https://example.test/nexus", "DooDesch-Mods/Test")

    def test_edit_replaces_the_given_message(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as temporary:
            previous = os.getcwd()
            try:
                os.chdir(temporary)
                responses = [{"channel_id": "456", "guild_id": "789"}, {"channel_id": "456", "id": "1580250268015132807"}, {"channel_id": "456", "id": "1580250268015132807"}]
                with patch.object(discord, "request_json", side_effect=responses) as request:
                    result = discord.announce("https://discord.com/api/webhooks/123/test", "456", {}, True, {}, "1580250268015132807")
                    self.assertEqual(result["status"], "confirmed")
                    edit = request.call_args_list[1]
                    self.assertEqual(edit.args[0], "https://discord.com/api/webhooks/123/test/messages/1580250268015132807")
                    self.assertEqual(edit.args[4], "PATCH")
            finally:
                os.chdir(previous)

    def test_changelog_names_old_and_new_version(self):
        manifest = {"version": "v4.0.0", "url": "https://github.com/UE4SS-RE/RE-UE4SS/releases/download/v4.0.0/UE4SS_v4.0.0.zip",
                    "acceptance": {"gameBuild": "26649725"}}
        text = discord.changelog(manifest, "v3.0.1")
        self.assertIn("- Update UE4SS from v3.0.1 to v4.0.0. Upstream notes: [UE4SS v4.0.0](https://github.com/UE4SS-RE/RE-UE4SS/releases/tag/v4.0.0)", text)
        self.assertIn("### Tested\n- Game build 26649725", text)

    def test_changelog_without_old_version(self):
        manifest = {"version": "v4.0.0", "url": "https://github.com/UE4SS-RE/RE-UE4SS/releases/download/v4.0.0/UE4SS_v4.0.0.zip"}
        text = discord.changelog(manifest, None)
        self.assertIn("- Ship UE4SS v4.0.0.", text)
        self.assertNotIn("Tested", text)

    def test_upstream_page_rejects_other_urls(self):
        with self.assertRaisesRegex(ValueError, "release download"):
            discord.upstream_page("https://example.test/UE4SS.zip")

if __name__ == "__main__":
    unittest.main()
