"""Tests for immich_saver (written test-first before implementation)."""

from __future__ import annotations

import http.server
import io
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import immich_saver


def _which(cmd: str) -> bool:
    return shutil.which(cmd) is not None


class MockImmichHandler(http.server.BaseHTTPRequestHandler):
    requests_log: list[dict] = []

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length) if length else b""

    def do_GET(self) -> None:
        self.requests_log.append({"method": "GET", "path": self.path})
        if self.path == "/api/tags":
            body = json.dumps([{"id": "tag-existing-id", "value": "other"}]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        raw = self._read_body()
        self.requests_log.append(
            {
                "method": "POST",
                "path": self.path,
                "headers": dict(self.headers),
                "body": raw,
            }
        )
        if self.path == "/api/tags":
            payload = json.loads(raw.decode())
            body = json.dumps({"id": "tag-compressed-1", "value": payload["name"]}).encode()
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/ntfy/"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return
        self.send_response(404)
        self.end_headers()

    def do_PUT(self) -> None:
        raw = self._read_body()
        self.requests_log.append(
            {
                "method": "PUT",
                "path": self.path,
                "content_type": self.headers.get("Content-Type", ""),
                "body": raw,
            }
        )
        if self.path.endswith("/original"):
            body = json.dumps({"status": "replaced", "id": "trash-copy-uuid-99"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/tags/tag-compressed-1/assets":
            body = json.dumps([{"id": "asset-1", "success": True}]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_DELETE(self) -> None:
        raw = self._read_body()
        self.requests_log.append({"method": "DELETE", "path": self.path, "body": raw})
        if self.path == "/api/assets":
            self.send_response(204)
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()


class ImmichSaverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="immich_saver_test_"))
        self.db_path = self.tmpdir / "state.db"
        self.conn = immich_saver.init_state_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_noisy_image(self, path: Path, size: tuple[int, int], mode: str = "RGB", **save_kwargs) -> Path:
        # Deterministic pseudo-random textured pixels so compression ratios are realistic.
        w, h = size
        raw = os.urandom(w * h * (4 if mode == "RGBA" else 3))
        img = Image.frombytes(mode, (w, h), raw)
        img.save(path, **save_kwargs)
        return path

    def test_01_jpeg_over_16mp_caps_resolution_and_saves_space(self) -> None:
        src = self._make_noisy_image(self.tmpdir / "big.jpg", (5000, 4000), quality=98)  # 20 MP
        out_dir = self.tmpdir / "out"
        out_dir.mkdir()
        result = immich_saver.compress_image(src, out_dir)
        self.assertEqual(result.status, "compressed")
        self.assertIsNotNone(result.output_path)
        self.assertEqual(result.output_path.suffix.lower(), ".jpg")
        self.assertLess(result.new_size, result.old_size * 0.85)
        with Image.open(result.output_path) as out_img:
            self.assertLessEqual(out_img.width * out_img.height, 16_000_000 + 20_000)

    def test_02_jpeg_preserves_exif_and_orientation_without_double_rotation(self) -> None:
        src = self.tmpdir / "oriented.jpg"
        # Create portrait-tagged sensor image (800x600 with Orientation=6 -> Rotate 90 CW)
        raw = os.urandom(1600 * 1200 * 3)
        img = Image.frombytes("RGB", (1600, 1200), raw)
        exif = Image.Exif()
        exif[0x0112] = 6  # Orientation = 6 (90 CW)
        exif[0x010F] = "SamsungTest"  # Make
        exif[0x9003] = "2024:05:10 14:22:10"  # DateTimeOriginal
        img.save(src, format="JPEG", quality=98, exif=exif)

        out_dir = self.tmpdir / "out"
        out_dir.mkdir()
        result = immich_saver.compress_image(src, out_dir)
        self.assertEqual(result.status, "compressed")
        with Image.open(result.output_path) as out_img:
            out_exif = out_img.getexif()
            self.assertEqual(out_exif.get(0x010F), "SamsungTest")
            self.assertEqual(out_exif.get(0x9003), "2024:05:10 14:22:10")
            # Pixel width/height stay in original sensor orientation if Orientation=6 is kept,
            # OR orientation=1 if pixels were transposed — verify consistency!
            orient = out_exif.get(0x0112, 1)
            if orient == 6:
                self.assertGreater(out_img.width, out_img.height)
            else:
                self.assertEqual(orient, 1)
                self.assertGreater(out_img.height, out_img.width)

    @unittest.skipUnless(_which("cwebp"), "cwebp required")
    def test_03_png_with_transparency_keeps_alpha_as_lossless_webp(self) -> None:
        src = self.tmpdir / "alpha.png"
        w, h = 1000, 1000
        # Photorealistic smooth waves + real alpha channel (< 255)
        rows = bytearray()
        for y in range(h):
            a = 128 if (y % 4 == 0) else 255
            sy = math.sin(y * 0.03)
            for x in range(w):
                v1 = int((math.sin(x * 0.02 + sy) + 1.0) * 127)
                v2 = int((math.cos(x * 0.015 - sy) + 1.0) * 127)
                v3 = (v1 ^ v2) & 0xFF
                rows.extend((v1, v2, v3, a))
        img = Image.frombytes("RGBA", (w, h), bytes(rows))
        img.save(src, format="PNG", compress_level=1)
        self.assertGreater(src.stat().st_size, 250_000)

        out_dir = self.tmpdir / "out"
        out_dir.mkdir()
        result = immich_saver.compress_image(src, out_dir)
        self.assertEqual(result.status, "compressed")
        self.assertEqual(result.output_path.suffix.lower(), ".webp")
        with Image.open(result.output_path) as out_img:
            self.assertIn("A", out_img.mode)

    @unittest.skipUnless(_which("cwebp"), "cwebp required")
    def test_04_small_opaque_png_screenshot_uses_lossless_webp(self) -> None:
        src = self.tmpdir / "screenshot.png"
        # Realistic screenshot: flat dark UI + embedded smooth gradient photo card (> 250 KB, <= 1.5 MB)
        w, h = 1080, 2340
        img = Image.new("RGB", (w, h), (20, 24, 30))
        cw, ch = 900, 1100
        card_bytes = bytearray()
        for y in range(ch):
            sy = math.sin(y * 0.025)
            for x in range(cw):
                v1 = int((math.sin(x * 0.018 + sy) + 1.0) * 127)
                v2 = int((math.cos(x * 0.021 - sy) + 1.0) * 127)
                v3 = int((math.sin((x + y) * 0.01) + 1.0) * 127)
                card_bytes.extend((v1, v2, v3))
        card = Image.frombytes("RGB", (cw, ch), bytes(card_bytes))
        img.paste(card, (90, 200))
        img.save(src, format="PNG", compress_level=1)
        sz = src.stat().st_size
        self.assertGreater(sz, 250_000)
        self.assertLessEqual(sz, 1_500_000)

        out_dir = self.tmpdir / "out"
        out_dir.mkdir()
        result = immich_saver.compress_image(src, out_dir)
        self.assertEqual(result.status, "compressed")
        self.assertEqual(result.output_path.suffix.lower(), ".webp")
        self.assertLess(result.new_size, result.old_size * 0.85)

    def test_05_large_opaque_png_converts_to_jpg_q85(self) -> None:
        src = self._make_noisy_image(self.tmpdir / "render.png", (1600, 1200), mode="RGB", format="PNG")
        self.assertGreater(src.stat().st_size, 1_500_000)

        out_dir = self.tmpdir / "out"
        out_dir.mkdir()
        result = immich_saver.compress_image(src, out_dir)
        self.assertEqual(result.status, "compressed")
        self.assertEqual(result.output_path.suffix.lower(), ".jpg")
        self.assertLess(result.new_size, result.old_size * 0.85)

    @unittest.skipUnless(_which("ffmpeg") and _which("ffprobe"), "ffmpeg/ffprobe required")
    def test_06_video_over_1080p_scales_down_and_shrinks(self) -> None:
        src = self.tmpdir / "high_bitrate_4k.mp4"
        # Generate a 2-second high-bitrate 2560x1440 noisy test video (> 2 MB)
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=size=2560x1440:rate=24",
                "-t", "2", "-c:v", "libx264", "-crf", "5", "-preset", "ultrafast",
                str(src),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.assertGreater(src.stat().st_size, 2_000_000)

        out_dir = self.tmpdir / "out"
        out_dir.mkdir()
        result = immich_saver.compress_video(src, out_dir)
        self.assertEqual(result.status, "compressed")
        self.assertEqual(result.output_path.suffix.lower(), ".mp4")
        self.assertLess(result.new_size, result.old_size * 0.85)

        probe = immich_saver.probe_video(result.output_path)
        self.assertLessEqual(min(probe["width"], probe["height"]), 1080)

    def test_07_min_savings_gate_skips_when_already_optimized(self) -> None:
        src = self.tmpdir / "already_small.jpg"
        # Flat gradient compressed at Q60 -> Q85 won't shrink by 15%
        img = Image.new("RGB", (1400, 1400), (100, 140, 200))
        img.save(src, format="JPEG", quality=60)
        # Pad with enough entropy or make a Q75 textured image > 250 KB
        raw = os.urandom(900 * 600 * 3)
        img2 = Image.frombytes("RGB", (900, 600), raw)
        img2.save(src, format="JPEG", quality=75)
        self.assertGreater(src.stat().st_size, 250_000)

        out_dir = self.tmpdir / "out"
        out_dir.mkdir()
        result = immich_saver.compress_image(src, out_dir)
        self.assertEqual(result.status, "skipped_no_gain")
        self.assertIsNone(result.output_path)

    def test_08_eligibility_and_sqlite_tracking_prevents_recompression(self) -> None:
        small_img = self.tmpdir / "tiny.jpg"
        Image.new("RGB", (100, 100), (1, 2, 3)).save(small_img)
        big_img = self._make_noisy_image(self.tmpdir / "photo.jpg", (1200, 900), quality=95)

        # Case A: small file -> skipped_small
        a_small = immich_saver.AssetRecord(
            id="a-small",
            asset_type="IMAGE",
            original_path=str(small_img),
            original_file_name="tiny.jpg",
            device_asset_id="da-1",
            device_id="dev-1",
            checksum_hex="aa11",
            file_created_at="2026-12-10T00:00:00Z",
            file_modified_at="2026-12-10T00:00:00Z",
            duration=None,
            is_in_keep_original=False,
            has_compressed_tag=False,
        )
        self.assertEqual(immich_saver.should_process_asset(self.conn, a_small), "skipped_small")

        # Case B: Keep Original album -> skipped_keep_original (and dynamic!)
        a_keep = immich_saver.AssetRecord(
            id="a-keep",
            asset_type="IMAGE",
            original_path=str(big_img),
            original_file_name="photo.jpg",
            device_asset_id="da-2",
            device_id="dev-1",
            checksum_hex="bb22",
            file_created_at="2026-12-10T00:00:00Z",
            file_modified_at="2026-12-10T00:00:00Z",
            duration=None,
            is_in_keep_original=True,
            has_compressed_tag=False,
        )
        self.assertEqual(immich_saver.should_process_asset(self.conn, a_keep), "skipped_keep_original")

        # Case C: already tagged 'compressed' -> skipped_already_tagged
        a_tagged = immich_saver.AssetRecord(
            id="a-tagged",
            asset_type="IMAGE",
            original_path=str(big_img),
            original_file_name="photo.jpg",
            device_asset_id="da-3",
            device_id="dev-1",
            checksum_hex="cc33",
            file_created_at="2026-12-10T00:00:00Z",
            file_modified_at="2026-12-10T00:00:00Z",
            duration=None,
            is_in_keep_original=False,
            has_compressed_tag=True,
        )
        self.assertEqual(immich_saver.should_process_asset(self.conn, a_tagged), "skipped_already_tagged")

        # Case D: compressed once -> recorded in SQLite -> second pass skips even if Immich updated checksum!
        a_new = immich_saver.AssetRecord(
            id="a-new",
            asset_type="IMAGE",
            original_path=str(big_img),
            original_file_name="photo.jpg",
            device_asset_id="da-4",
            device_id="dev-1",
            checksum_hex="dd44",
            file_created_at="2026-12-10T00:00:00Z",
            file_modified_at="2026-12-10T00:00:00Z",
            duration=None,
            is_in_keep_original=False,
            has_compressed_tag=False,
        )
        self.assertEqual(immich_saver.should_process_asset(self.conn, a_new), "process")
        immich_saver.record_state(self.conn, "a-new", "dd44", "compressed", 1000, 400)
        a_new_updated_checksum = immich_saver.AssetRecord(
            **{**a_new.__dict__, "checksum_hex": "ee55"}
        )
        self.assertEqual(immich_saver.should_process_asset(self.conn, a_new_updated_checksum), "skipped_state_db")

    def test_09_immich_api_replace_trash_delete_and_tag_flow(self) -> None:
        MockImmichHandler.requests_log = []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockImmichHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            comp_file = self.tmpdir / "compressed.jpg"
            comp_file.write_bytes(b"\xff\xd8\xff\xd9testbytes")
            asset = immich_saver.AssetRecord(
                id="asset-1",
                asset_type="IMAGE",
                original_path=str(self.tmpdir / "orig.jpg"),
                original_file_name="orig.jpg",
                device_asset_id="1000275449",
                device_id="dev-hash-1",
                checksum_hex="abcd",
                file_created_at="2026-12-10T00:00:00Z",
                file_modified_at="2026-12-10T00:00:00Z",
                duration=None,
                is_in_keep_original=False,
                has_compressed_tag=False,
            )
            client = immich_saver.ImmichClient(f"http://127.0.0.1:{port}", "secret-key")
            tag_id = client.ensure_tag("compressed")
            self.assertEqual(tag_id, "tag-compressed-1")

            client.replace_and_cleanup(asset, comp_file, tag_id, delete_trash_copy=True)

            paths = [(r["method"], r["path"]) for r in MockImmichHandler.requests_log]
            self.assertIn(("PUT", "/api/assets/asset-1/original"), paths)
            self.assertIn(("DELETE", "/api/assets"), paths)
            self.assertIn(("PUT", "/api/tags/tag-compressed-1/assets"), paths)

            del_req = next(r for r in MockImmichHandler.requests_log if r["method"] == "DELETE")
            self.assertEqual(json.loads(del_req["body"].decode()), {"ids": ["trash-copy-uuid-99"], "force": True})
        finally:
            server.shutdown()
            server.server_close()

    def test_10_ntfy_notification_sends_summary_and_handles_missing_topic(self) -> None:
        MockImmichHandler.requests_log = []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockImmichHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            # Should not raise when topic is empty
            immich_saver.send_ntfy(f"http://127.0.0.1:{port}/ntfy", "", "Title", "Body")
            self.assertEqual(len(MockImmichHandler.requests_log), 0)

            immich_saver.send_ntfy(f"http://127.0.0.1:{port}/ntfy", "my-topic", "Immich Saver", "Freed 50 MB")
            self.assertEqual(len(MockImmichHandler.requests_log), 1)
            req = MockImmichHandler.requests_log[0]
            self.assertEqual(req["path"], "/ntfy/my-topic")
            self.assertEqual(req["body"].decode(), "Freed 50 MB")
            self.assertEqual(req["headers"].get("Title"), "Immich Saver")
        finally:
            server.shutdown()
            server.server_close()

    def test_11_fetch_immich_assets_parses_psql_json(self) -> None:
        sample_json = json.dumps(
            [
                {
                    "id": "uuid-1",
                    "asset_type": "IMAGE",
                    "original_path": "/storage/XXXX-XXXX/Immich/library/admin/a.jpg",
                    "original_file_name": "a.jpg",
                    "device_asset_id": "1001",
                    "device_id": "dev-1",
                    "checksum_hex": "deadbeef",
                    "file_created_at": "2026-12-10T00:00:00.000Z",
                    "file_modified_at": "2026-12-10T00:00:00.000Z",
                    "duration": None,
                    "is_in_keep_original": False,
                    "has_compressed_tag": False,
                }
            ]
        )
        fake_res = subprocess.CompletedProcess(args=["psql"], returncode=0, stdout=sample_json, stderr="")
        with mock.patch("subprocess.run", return_value=fake_res):
            assets = immich_saver.fetch_immich_assets()
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0].asset_type, "IMAGE")
        self.assertEqual(assets[0].id, "uuid-1")

    def test_12_fetch_immich_assets_friendly_error_when_pg_down(self) -> None:
        fake_res = subprocess.CompletedProcess(
            args=["psql"], returncode=2, stdout="", stderr="psql: error: connection refused"
        )
        with mock.patch("subprocess.run", return_value=fake_res):
            with self.assertRaises(RuntimeError) as ctx:
                immich_saver.fetch_immich_assets()
        self.assertIn("start_immich.sh", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
