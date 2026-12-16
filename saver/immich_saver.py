#!/usr/bin/env python3
"""Google Photos 'Storage Saver' style compressor for Immich on Termux/Android."""

from __future__ import annotations

import argparse
import json
import math
import mimetypes
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

MAX_IMAGE_PIXELS = 16_000_000
MAX_VIDEO_SHORT_SIDE = 1080
MIN_IMAGE_BYTES = 250_000
MIN_VIDEO_BYTES = 2_000_000
PNG_TO_JPEG_THRESHOLD_BYTES = 1_500_000
MIN_SAVINGS_RATIO = 0.15  # Require at least 15% size reduction
JPEG_QUALITY = 85

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".3gp", ".avi"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}

DEFAULT_BUNDLED_EXIFTOOL = Path.home() / "immich/app/node_modules/exiftool-vendored.pl/bin/exiftool"


@dataclass
class AssetRecord:
    id: str
    asset_type: str
    original_path: str
    original_file_name: str
    device_asset_id: str
    device_id: str
    checksum_hex: str
    file_created_at: str
    file_modified_at: str
    duration: str | None
    is_in_keep_original: bool
    has_compressed_tag: bool


@dataclass
class CompressionResult:
    status: str  # "compressed", "skipped_no_gain", "skipped_unsupported", "error"
    output_path: Path | None = None
    old_size: int = 0
    new_size: int = 0
    error: str | None = None


def find_exiftool_cmd() -> list[str] | None:
    """Return command prefix to run exiftool, preferring system exiftool or Immich's bundled Perl copy."""
    if shutil.which("exiftool"):
        return ["exiftool"]
    if DEFAULT_BUNDLED_EXIFTOOL.is_file() and shutil.which("perl"):
        return ["perl", str(DEFAULT_BUNDLED_EXIFTOOL)]
    return None


def copy_metadata_exiftool(src: Path, dst: Path, extra_args: list[str] | None = None) -> bool:
    """Copy all EXIF/XMP/QuickTime tags from src to dst via exiftool if available."""
    cmd = find_exiftool_cmd()
    if not cmd:
        return False
    args = [
        *cmd,
        "-TagsFromFile",
        str(src),
        "-all:all",
        "-unsafe",
        "-overwrite_original",
        *(extra_args or []),
        str(dst),
    ]
    res = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return res.returncode == 0


def init_state_db(db_path: Path) -> sqlite3.Connection:
    """Initialize local SQLite state table tracking processed asset IDs."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS processed_assets (
            asset_id TEXT PRIMARY KEY,
            checksum_hex TEXT NOT NULL,
            status TEXT NOT NULL,
            old_size INTEGER NOT NULL,
            new_size INTEGER NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.commit()
    return conn


def record_state(
    conn: sqlite3.Connection,
    asset_id: str,
    checksum_hex: str,
    status: str,
    old_size: int,
    new_size: int,
) -> None:
    conn.execute(
        """
        INSERT INTO processed_assets (asset_id, checksum_hex, status, old_size, new_size, updated_at)
        VALUES (?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(asset_id) DO UPDATE SET
            checksum_hex=excluded.checksum_hex,
            status=excluded.status,
            old_size=excluded.old_size,
            new_size=excluded.new_size,
            updated_at=datetime('now')
        """,
        (asset_id, checksum_hex, status, old_size, new_size),
    )
    conn.commit()


def should_process_asset(conn: sqlite3.Connection, asset: AssetRecord) -> str:
    """Decide whether an asset should be compressed or skipped, and return the reason."""
    if asset.is_in_keep_original:
        return "skipped_keep_original"
    if asset.has_compressed_tag:
        return "skipped_already_tagged"

    row = conn.execute(
        "SELECT checksum_hex, status FROM processed_assets WHERE asset_id = ?",
        (asset.id,),
    ).fetchone()
    if row is not None:
        prev_checksum, prev_status = row
        if prev_status == "compressed":
            return "skipped_state_db"
        if prev_checksum == asset.checksum_hex and prev_status in {
            "skipped_no_gain",
            "skipped_unsupported",
        }:
            return "skipped_state_db"

    path = Path(asset.original_path)
    if not path.is_file():
        return "skipped_missing"

    size = path.stat().st_size
    ext = path.suffix.lower()
    if asset.asset_type == "VIDEO" or ext in VIDEO_EXTENSIONS:
        if size < MIN_VIDEO_BYTES:
            return "skipped_small"
    elif asset.asset_type == "IMAGE" or ext in IMAGE_EXTENSIONS:
        if size < MIN_IMAGE_BYTES:
            return "skipped_small"
    else:
        return "skipped_unsupported"

    return "process"


def _has_real_alpha(img: Image.Image) -> bool:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        alpha_min, _ = rgba.getextrema()[3]
        return alpha_min < 255
    return False


def _resize_to_16mp_if_needed(img: Image.Image) -> Image.Image:
    pixels = img.width * img.height
    if pixels <= MAX_IMAGE_PIXELS:
        return img
    scale = math.sqrt(MAX_IMAGE_PIXELS / pixels)
    new_w = max(1, int(img.width * scale))
    new_h = max(1, int(img.height * scale))
    return img.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _encode_lossless_webp(src_png: Path, dst_webp: Path) -> bool:
    if shutil.which("cwebp"):
        res = subprocess.run(
            ["cwebp", "-quiet", "-lossless", "-q", "100", "-m", "6", str(src_png), "-o", str(dst_webp)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        return res.returncode == 0 and dst_webp.is_file()
    with Image.open(src_png) as img:
        img.save(dst_webp, format="WEBP", lossless=True, method=6)
    return dst_webp.is_file()


def compress_image(src: Path, work_dir: Path) -> CompressionResult:
    """Compress a photo using Storage Saver rules (16 MP cap, JPG Q85, lossless WebP for small/alpha PNG)."""
    old_size = src.stat().st_size
    ext = src.suffix.lower()

    if ext in {".heic", ".heif"}:
        # HEIC is already smaller than JPEG Q85; only resize/convert if huge.
        if old_size <= 3_000_000:
            return CompressionResult("skipped_no_gain", None, old_size, old_size)

    try:
        with Image.open(src) as img:
            has_alpha = ext == ".png" and _has_real_alpha(img)

            # Small opaque PNGs (screenshots/diagrams) & transparent PNGs -> lossless WebP
            if ext == ".png" and (has_alpha or old_size <= PNG_TO_JPEG_THRESHOLD_BYTES):
                out_path = work_dir / f"{src.stem}.webp"
                if not _encode_lossless_webp(src, out_path):
                    return CompressionResult("error", None, old_size, old_size, "cwebp failed")
                copy_metadata_exiftool(src, out_path)
            else:
                out_path = work_dir / f"{src.stem}.jpg"
                exif_bytes = img.info.get("exif")
                resized = _resize_to_16mp_if_needed(img)
                if resized.mode != "RGB":
                    resized = resized.convert("RGB")
                save_kwargs: dict[str, Any] = {
                    "format": "JPEG",
                    "quality": JPEG_QUALITY,
                    "optimize": True,
                    "progressive": True,
                    "subsampling": "4:2:0",
                }
                if exif_bytes:
                    save_kwargs["exif"] = exif_bytes
                resized.save(out_path, **save_kwargs)
                copy_metadata_exiftool(src, out_path)

        new_size = out_path.stat().st_size
        if new_size >= old_size * (1.0 - MIN_SAVINGS_RATIO):
            out_path.unlink(missing_ok=True)
            return CompressionResult("skipped_no_gain", None, old_size, old_size)

        stat = src.stat()
        os.utime(out_path, (stat.st_atime, stat.st_mtime))
        return CompressionResult("compressed", out_path, old_size, new_size)
    except Exception as exc:
        return CompressionResult("error", None, old_size, old_size, str(exc))


def probe_video(src: Path) -> dict[str, Any]:
    """Return width, height, and codec of the first video stream via ffprobe."""
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_streams",
            "-show_format",
            str(src),
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    info = json.loads(res.stdout)
    vstream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    return {
        "width": int(vstream.get("width", 0)),
        "height": int(vstream.get("height", 0)),
        "codec": vstream.get("codec_name", ""),
    }


def compress_video(src: Path, work_dir: Path, threads: int = 2) -> CompressionResult:
    """Re-encode video to 1080p max H.264 CRF 23 (Storage Saver) with nice -n 19."""
    old_size = src.stat().st_size
    out_path = work_dir / f"{src.stem}.mp4"
    try:
        meta = probe_video(src)
        w, h = meta["width"], meta["height"]
        cmd = []
        if shutil.which("nice"):
            cmd.extend(["nice", "-n", "19"])
        cmd.extend(["ffmpeg", "-y", "-i", str(src), "-map_metadata", "0"])
        if w > 0 and h > 0 and min(w, h) > MAX_VIDEO_SHORT_SIDE:
            cmd.extend(["-vf", f"scale='if(gt(iw,ih),-2,{MAX_VIDEO_SHORT_SIDE})':'if(gt(iw,ih),{MAX_VIDEO_SHORT_SIDE},-2)'"])
        cmd.extend(
            [
                "-c:v",
                "libx264",
                "-crf",
                "23",
                "-preset",
                "veryfast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-movflags",
                "+faststart",
                "-threads",
                str(threads),
                str(out_path),
            ]
        )
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0 or not out_path.is_file():
            out_path.unlink(missing_ok=True)
            return CompressionResult("error", None, old_size, old_size, res.stderr[-400:])

        copy_metadata_exiftool(src, out_path, extra_args=["-api", "LargeFileSupport=1"])
        new_size = out_path.stat().st_size
        if new_size >= old_size * (1.0 - MIN_SAVINGS_RATIO):
            out_path.unlink(missing_ok=True)
            return CompressionResult("skipped_no_gain", None, old_size, old_size)

        stat = src.stat()
        os.utime(out_path, (stat.st_atime, stat.st_mtime))
        return CompressionResult("compressed", out_path, old_size, new_size)
    except Exception as exc:
        out_path.unlink(missing_ok=True)
        return CompressionResult("error", None, old_size, old_size, str(exc))


def _encode_multipart(fields: dict[str, str], file_field: str, file_path: Path) -> tuple[bytes, str]:
    boundary = f"----ImmichSaver{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        chunks.append(f"{v}\r\n".encode())

    mime, _ = mimetypes.guess_type(str(file_path))
    mime = mime or "application/octet-stream"
    chunks.append(f"--{boundary}\r\n".encode())
    chunks.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{file_path.name}"\r\n'.encode()
    )
    chunks.append(f"Content-Type: {mime}\r\n\r\n".encode())
    chunks.append(file_path.read_bytes())
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _urlopen(req: urllib.request.Request, timeout: int):
    host = urllib.parse.urlparse(req.full_url).hostname or ""
    if host in {"127.0.0.1", "localhost", "::1"}:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


class ImmichClient:
    """Minimal stdlib HTTP client for Immich v2.5.x asset replacement and tagging."""

    def __init__(self, base_url: str, api_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def _json_request(self, method: str, path: str, payload: Any = None) -> Any:
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"x-api-key": self.api_key, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        with _urlopen(req, timeout=120) as resp:
            raw = resp.read()
            return json.loads(raw.decode()) if raw else None

    def ensure_tag(self, name: str) -> str:
        tags = self._json_request("GET", "/api/tags") or []
        for t in tags:
            if t.get("value") == name or t.get("name") == name:
                return str(t["id"])
        created = self._json_request("POST", "/api/tags", {"name": name})
        return str(created["id"])

    def replace_and_cleanup(
        self,
        asset: AssetRecord,
        compressed_path: Path,
        tag_id: str | None,
        delete_trash_copy: bool = True,
    ) -> dict[str, Any]:
        new_name = f"{Path(asset.original_file_name).stem}{compressed_path.suffix.lower()}"
        fields = {
            "deviceAssetId": asset.device_asset_id,
            "deviceId": asset.device_id,
            "fileCreatedAt": asset.file_created_at,
            "fileModifiedAt": asset.file_modified_at,
            "filename": new_name,
        }
        if asset.duration:
            fields["duration"] = asset.duration

        body, content_type = _encode_multipart(fields, "assetData", compressed_path)
        req = urllib.request.Request(
            f"{self.base_url}/api/assets/{asset.id}/original",
            data=body,
            headers={
                "x-api-key": self.api_key,
                "Content-Type": content_type,
                "Accept": "application/json",
            },
            method="PUT",
        )
        with _urlopen(req, timeout=300) as resp:
            result = json.loads(resp.read().decode())

        trash_copy_id = result.get("id")
        if delete_trash_copy and trash_copy_id and trash_copy_id != asset.id:
            self._json_request("DELETE", "/api/assets", {"ids": [trash_copy_id], "force": True})

        if tag_id:
            self._json_request("PUT", f"/api/tags/{tag_id}/assets", {"ids": [asset.id]})
        return result


def fetch_immich_assets(keep_album_name: str = "Keep Original", tag_name: str = "compressed") -> list[AssetRecord]:
    """Query Immich PostgreSQL inside proot Debian for active assets."""
    sql = f"""
    SELECT COALESCE(json_agg(r), '[]'::json) FROM (
        SELECT
            a.id::text AS id,
            a.type AS asset_type,
            a."originalPath" AS original_path,
            a."originalFileName" AS original_file_name,
            a."deviceAssetId" AS device_asset_id,
            a."deviceId" AS device_id,
            encode(a.checksum, 'hex') AS checksum_hex,
            to_char(a."fileCreatedAt" AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS file_created_at,
            to_char(a."fileModifiedAt" AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS file_modified_at,
            a.duration,
            EXISTS (
                SELECT 1 FROM album_asset aa
                JOIN album al ON al.id = aa."albumId"
                WHERE aa."assetId" = a.id
                  AND al."deletedAt" IS NULL
                  AND lower(al."albumName") = lower('{keep_album_name.replace("'", "''")}')
            ) AS is_in_keep_original,
            EXISTS (
                SELECT 1 FROM tag_asset ta
                JOIN tag t ON t.id = ta."tagId"
                WHERE ta."assetId" = a.id
                  AND t.value = '{tag_name.replace("'", "''")}'
            ) AS has_compressed_tag
        FROM asset a
        WHERE a.status = 'active'
          AND a."isOffline" = false
          AND a."deletedAt" IS NULL
        ORDER BY a."createdAt" ASC
    ) r;
    """
    res = subprocess.run(
        [
            "proot-distro",
            "login",
            "debian",
            "--user",
            "postgres",
            "--",
            "psql",
            "-h",
            "/var/run/postgresql",
            "-d",
            "immich",
            "-t",
            "-A",
            "-c",
            sql,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(
            f"PostgreSQL query failed (is Immich/Postgres running? run ~/scripts_immich/start_immich.sh): {detail}"
        )
    rows = json.loads(res.stdout.strip() or "[]")
    return [AssetRecord(**row) for row in rows]


def send_ntfy(ntfy_url: str, topic: str, title: str, message: str, tags: str = "camera") -> bool:
    """Send push notification via ntfy; silently returns False on error or missing topic."""
    if not topic.strip():
        return False
    url = f"{ntfy_url.rstrip('/')}/{topic.strip().lstrip('/')}"
    req = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        headers={"Title": title, "Tags": tags},
        method="POST",
    )
    try:
        with _urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _fmt_bytes(n: int) -> str:
    if n >= 1024**3:
        return f"{n / (1024**3):.2f} GB"
    if n >= 1024**2:
        return f"{n / (1024**2):.1f} MB"
    return f"{n / 1024:.1f} KB"


def run_batch(
    immich_url: str,
    api_key: str,
    state_db: Path,
    work_dir: Path,
    ntfy_url: str,
    ntfy_topic: str,
    dry_run: bool = False,
    limit: int = 0,
    asset_id_filter: str = "",
) -> dict[str, int]:
    conn = init_state_db(state_db)
    work_dir.mkdir(parents=True, exist_ok=True)
    stats = {
        "photos": 0,
        "videos": 0,
        "old_bytes": 0,
        "new_bytes": 0,
        "skipped_keep": 0,
        "skipped_other": 0,
        "errors": 0,
    }

    try:
        assets = fetch_immich_assets()
        if asset_id_filter:
            assets = [a for a in assets if a.id == asset_id_filter]

        client = None if dry_run else ImmichClient(immich_url, api_key)
        tag_id = client.ensure_tag("compressed") if client else None

        processed = 0
        for asset in assets:
            if limit > 0 and processed >= limit:
                break
            decision = should_process_asset(conn, asset)
            if decision != "process":
                if decision == "skipped_keep_original":
                    stats["skipped_keep"] += 1
                else:
                    stats["skipped_other"] += 1
                if decision in {"skipped_already_tagged", "skipped_small", "skipped_unsupported"}:
                    sz = Path(asset.original_path).stat().st_size if Path(asset.original_path).is_file() else 0
                    record_state(conn, asset.id, asset.checksum_hex, decision, sz, sz)
                continue

            src = Path(asset.original_path)
            with tempfile.TemporaryDirectory(dir=str(work_dir)) as td:
                tdir = Path(td)
                is_video = asset.asset_type == "VIDEO" or src.suffix.lower() in VIDEO_EXTENSIONS
                res = compress_video(src, tdir) if is_video else compress_image(src, tdir)

                if res.status == "compressed" and res.output_path is not None:
                    if dry_run:
                        print(f"[DRY-RUN] {src.name}: {_fmt_bytes(res.old_size)} -> {_fmt_bytes(res.new_size)}")
                    else:
                        assert client is not None
                        client.replace_and_cleanup(asset, res.output_path, tag_id, delete_trash_copy=True)
                        # Read updated checksum from Postgres on next run or record placeholder until next check;
                        # note Immich recomputes checksum for replaced file, so store 'replaced' status safely.
                        record_state(conn, asset.id, asset.checksum_hex, "compressed", res.old_size, res.new_size)
                        print(f"[OK] {src.name}: {_fmt_bytes(res.old_size)} -> {_fmt_bytes(res.new_size)}")
                    if is_video:
                        stats["videos"] += 1
                    else:
                        stats["photos"] += 1
                    stats["old_bytes"] += res.old_size
                    stats["new_bytes"] += res.new_size
                    processed += 1
                elif res.status in {"skipped_no_gain", "skipped_unsupported"}:
                    if not dry_run:
                        record_state(conn, asset.id, asset.checksum_hex, res.status, res.old_size, res.old_size)
                    stats["skipped_other"] += 1
                else:
                    print(f"[ERR] {src.name}: {res.error}", file=sys.stderr)
                    stats["errors"] += 1

        saved = stats["old_bytes"] - stats["new_bytes"]
        if (stats["photos"] + stats["videos"] > 0 or stats["errors"] > 0) and not dry_run:
            msg = (
                f"Compressed {stats['photos']} photos + {stats['videos']} videos: "
                f"{_fmt_bytes(stats['old_bytes'])} -> {_fmt_bytes(stats['new_bytes'])} "
                f"(saved {_fmt_bytes(saved)}). "
                f"Skipped {stats['skipped_keep']} in Keep Original."
            )
            if stats["errors"]:
                msg += f" Errors: {stats['errors']}."
            send_ntfy(ntfy_url, ntfy_topic, "Immich Storage Saver", msg)
    finally:
        conn.close()

    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Immich Google Photos Storage Saver compressor")
    parser.add_argument("--dry-run", action="store_true", help="Compress to temp only, do not replace in Immich")
    parser.add_argument("--limit", type=int, default=0, help="Max assets to compress this run (0 = unlimited)")
    parser.add_argument("--asset-id", default="", help="Compress a single asset UUID")
    parser.add_argument("--test-ntfy", action="store_true", help="Send a test ntfy notification and exit")
    args = parser.parse_args()

    immich_url = os.environ.get("IMMICH_URL", "http://127.0.0.1:2283")
    api_key = os.environ.get("IMMICH_API_KEY", "")
    ntfy_url = os.environ.get("NTFY_URL", "https://ntfy.sh")
    ntfy_topic = os.environ.get("NTFY_TOPIC", "")
    state_db = Path(os.environ.get("SAVER_STATE_DB", str(Path.home() / "immich/saver_state.db")))
    work_dir = Path(os.environ.get("SAVER_WORK_DIR", str(Path.home() / "immich/saver_tmp")))

    if args.test_ntfy:
        ok = send_ntfy(ntfy_url, ntfy_topic, "Immich Storage Saver", "Test notification from Immich Android server!")
        print("ntfy sent:" if ok else "ntfy failed or NTFY_TOPIC unset")
        return 0 if ok else 1

    if not args.dry_run and not api_key:
        print("ERROR: IMMICH_API_KEY is required (set in ~/immich/compressor.env)", file=sys.stderr)
        return 2

    try:
        stats = run_batch(
            immich_url=immich_url,
            api_key=api_key,
            state_db=state_db,
            work_dir=work_dir,
            ntfy_url=ntfy_url,
            ntfy_topic=ntfy_topic,
            dry_run=args.dry_run,
            limit=args.limit,
            asset_id_filter=args.asset_id,
        )
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(stats))
    return 0 if stats["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
