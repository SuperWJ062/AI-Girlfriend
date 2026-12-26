"""角色、好感度与记忆库一键导出备份模块（自动排除 API Key）。"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Callable

from fastapi import APIRouter
from fastapi.responses import Response


def create_backup_router(
    *,
    get_app_root: Callable[[], Path],
    get_data_root: Callable[[], Path],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/backup/export")
    async def export_backup() -> Response:
        app_root = get_app_root()
        data_root = get_data_root()
        dsh_home = app_root / "dsh-bridge" / "dsh-home"

        candidates: list[tuple[Path, str]] = [
            (app_root / "config" / "characters.json", "config/characters.json"),
            (app_root / "config" / "avatar_appearance.txt", "config/avatar_appearance.txt"),
            (data_root / "state.json", "heygem-data/state.json"),
            (data_root / "affinity.json", "heygem-data/affinity.json"),
            (dsh_home / "long-term-memory.sqlite", "dsh-home/long-term-memory.sqlite"),
        ]

        # 收集每个独立角色的亲密度文件
        char_data_dir = data_root / "characters"
        if char_data_dir.is_dir():
            for p in sorted(char_data_dir.glob("*/affinity.json")):
                rel = p.relative_to(data_root).as_posix()
                candidates.append((p, f"heygem-data/{rel}"))

        # 收集每个独立角色的长期记忆库
        char_dsh_dir = dsh_home / "characters"
        if char_dsh_dir.is_dir():
            for p in sorted(char_dsh_dir.glob("*/long-term-memory.sqlite")):
                rel = p.relative_to(dsh_home).as_posix()
                candidates.append((p, f"dsh-home/{rel}"))

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            manifest_lines = [
                "AI-Girlfriend 个人数据备份（不包含 API Key）",
                f"导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                "包含文件:",
            ]
            for src, arcname in candidates:
                if src.is_file():
                    zf.write(src, arcname=arcname)
                    manifest_lines.append(f"  - {arcname}")
            zf.writestr("README-BACKUP.txt", "\n".join(manifest_lines) + "\n")

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        filename = f"ai-girlfriend-backup-{stamp}.zip"
        return Response(
            content=buf.getvalue(),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    return router
