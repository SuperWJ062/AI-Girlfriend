"""AI-Girlfriend 一键离线回归体检脚本（零污染，全隔离）。
用法：
  d:\AI-Girlfriend\runtime\python311\python.exe d:\AI-Girlfriend\app\scripts\run-regression-tests.py
"""
from __future__ import annotations

import asyncio
import importlib.metadata
import importlib.util
import json
import py_compile
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VENV_SITE = ROOT / "runtime" / "python311" / "Lib" / "site-packages"
sys.path.insert(0, str(VENV_SITE))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "app" / "ui"))
sys.path.insert(0, str(ROOT / "app" / "dsh-bridge"))

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    tag = "PASS" if ok else "FAIL"
    print(f"[{tag}] {name}" + (f" — {detail}" if detail else ""))


# 1. 核心 Python 环境版本护栏
critical_pkgs = ("torch", "transformers", "funasr", "numpy", "fastapi", "uvicorn", "httpx")
versions: dict[str, str] = {}
missing_pkgs: list[str] = []
for pkg in critical_pkgs:
    try:
        versions[pkg] = importlib.metadata.version(pkg)
    except importlib.metadata.PackageNotFoundError:
        missing_pkgs.append(pkg)
transformers_ok = versions.get("transformers", "").startswith("4.")
check(
    "核心 Python 依赖版本护栏",
    not missing_pkgs and transformers_ok,
    ", ".join(f"{k}={v}" for k, v in versions.items()) + (f" | MISSING={missing_pkgs}" if missing_pkgs else ""),
)

# 2. 核心 Python 文件语法编译（含拆分后的子模块）
py_files = [
    ROOT / "app/ui/server.py",
    ROOT / "app/ui/affinity.py",
    ROOT / "app/ui/llm_providers.py",
    ROOT / "app/ui/characters.py",
    ROOT / "app/ui/asr_correct.py",
    ROOT / "app/ui/backup.py",
    ROOT / "app/ui/voices.py",
    ROOT / "app/dsh-bridge/server.py",
    ROOT / "app/dsh-bridge/long_term_memory.py",
    ROOT / "app/ditto-server/server.py",
    ROOT / "app/ditto-server/worker.py",
    ROOT / "app/omnivoice/server.py",
    ROOT / "app/speech-to-speech/src/speech_to_speech/STT/paraformer_handler.py",
]
bad_py = []
for f in py_files:
    try:
        py_compile.compile(str(f), doraise=True)
    except Exception as exc:
        bad_py.append(f"{f.name}: {exc}")
check(f"Python 模块语法编译 ({len(py_files)} files)", not bad_py, "; ".join(bad_py) or "全部通过")

# 3. 前端全部 JS 文件语法检查
js_files = [
    ROOT / "app/ui/static/providers-panel.js",
    ROOT / "app/ui/static/characters-panel.js",
    ROOT / "app/ui/static/voices-panel.js",
    ROOT / "app/ui/static/affinity-panel.js",
    ROOT / "app/ui/static/memory-panel.js",
    ROOT / "app/ui/static/app.js",
]
node_bin = shutil.which("node")
if node_bin:
    bad_js = []
    for jf in js_files:
        proc = subprocess.run([node_bin, "--check", str(jf)], capture_output=True, text=True)
        if proc.returncode != 0:
            bad_js.append(f"{jf.name}: {proc.stderr.strip()}")
    check(f"前端 JS 语法检查 ({len(js_files)} files)", not bad_js, "; ".join(bad_js) or "全部通过")
else:
    check("前端 JS 语法检查", True, "未检测到 node，已跳过")

# 4. 好感度状态机全 6 档测试
import affinity as aff_mod  # noqa: E402

with tempfile.TemporaryDirectory() as td:
    af = aff_mod.Affinity(Path(td) / "affinity.json")
    all_ok = True
    for lv in range(6):
        st = af.set_level(lv)
        ctx = af.opening_context()
        if st["level"] != lv or st["personaLevel"] != lv or aff_mod.LEVELS[lv][1] not in ctx:
            all_ok = False
    af.set_level(0)
    for _ in range(3):
        st = af.record_turn()
    all_ok = all_ok and st["level"] == st["personaLevel"] and st["turns"] == 3
    check("Affinity 6 档切换与实时快照同步", all_ok, "L0~L5 + record_turn 正常")

# 5. DSH-Bridge 提示词拼装逻辑
dsh_spec = importlib.util.spec_from_file_location("dsh_srv", ROOT / "app/dsh-bridge/server.py")
dsh_srv = importlib.util.module_from_spec(dsh_spec)
sys.modules["dsh_srv"] = dsh_srv
dsh_spec.loader.exec_module(dsh_srv)

msgs = [
    dsh_srv.ChatMessage(role="system", content="你是高颖"),
    dsh_srv.ChatMessage(role="user", content="今晚想吃什么？"),
    dsh_srv.ChatMessage(role="user", content="Please reply to my message in zh."),
]
sp, up = dsh_srv.split_messages(msgs)
check("DSH split_messages 过滤附加语言指令", sp == "你是高颖" and up == "今晚想吃什么？", f"user='{up}'")

long_txt = "第一句话讲完这里停一下。第二句话也差不多这么长，刚好用来测试数字人通道超过七十二字的时候会不会在标点处干净截断。第三句话应该会被截掉不会送进数字人渲染队列里。"
clipped = dsh_srv.spoken_text_for_mode(long_txt, "digital-human")
check("DSH 数字人 72 字标点截断兜底", len(clipped) <= 72 and clipped.endswith("。"), f"{len(clipped)}字")

# 5b. DSH 按 X-Character-Id 隔离独立记忆库验证
from fastapi.testclient import TestClient  # noqa: E402

with tempfile.TemporaryDirectory() as dsh_td:
    dsh_td_p = Path(dsh_td)
    orig_cfg = dict(dsh_srv._cfg)
    orig_stores = dict(dsh_srv._stores)
    orig_store = dsh_srv._store
    dsh_srv._cfg["dsh_home"] = str(dsh_td_p)
    dsh_srv._stores.clear()
    dsh_srv._store = None
    try:
        from long_term_memory import MemoryStore
        # 注入无 embedding 的轻量 MemoryStore 以验证按角色分库
        dsh_srv._stores["xiaoman"] = MemoryStore(dsh_td_p / "long-term-memory.sqlite", None)
        dsh_srv._stores["char_b"] = MemoryStore(dsh_srv.char_dsh_home("char_b") / "long-term-memory.sqlite", None)
        with TestClient(dsh_srv.app) as dsh_client:
            dsh_client.post("/memory/facts", headers={"X-Character-Id": "xiaoman"}, json={"key": "秘密", "value": "高颖专属记忆"})
            dsh_client.post("/memory/facts", headers={"X-Character-Id": "char_b"}, json={"key": "秘密", "value": "角色B专属记忆"})
            facts_a = [f["value"] for f in dsh_client.get("/memory", headers={"X-Character-Id": "xiaoman"}).json()["facts"]]
            facts_b = [f["value"] for f in dsh_client.get("/memory", headers={"X-Character-Id": "char_b"}).json()["facts"]]
            check(
                "DSH 按角色 ID 物理隔离记忆库",
                facts_a == ["高颖专属记忆"] and facts_b == ["角色B专属记忆"],
                f"A={facts_a}, B={facts_b}",
            )
    finally:
        dsh_srv._cfg = orig_cfg
        dsh_srv._stores = orig_stores
        dsh_srv._store = orig_store

# 6. UI Server 模块化路由集成测试（全隔离临时文件）
ui_spec = importlib.util.spec_from_file_location("ui_srv", ROOT / "app/ui/server.py")
ui_srv = importlib.util.module_from_spec(ui_spec)
sys.modules["ui_srv"] = ui_srv
ui_spec.loader.exec_module(ui_srv)

with tempfile.TemporaryDirectory() as td:
    td_p = Path(td)
    tmp_chars = td_p / "characters.json"
    tmp_state = td_p / "state.json"
    tmp_aff = td_p / "affinity.json"
    tmp_prov = td_p / "llm-provider.json"
    shutil.copy2(ROOT / "app/config/characters.json", tmp_chars)
    shutil.copy2(ROOT / "app/heygem-data/state.json", tmp_state)
    shutil.copy2(ROOT / "app/heygem-data/affinity.json", tmp_aff)
    if (ROOT / "app/heygem-data/llm-provider.json").exists():
        shutil.copy2(ROOT / "app/heygem-data/llm-provider.json", tmp_prov)

    orig_chars = ui_srv.CHARACTERS_CONFIG_FILE
    orig_state = ui_srv.STATE_FILE
    orig_aff = ui_srv.affinity
    orig_aff_pool = dict(ui_srv._affinity_pool)
    orig_data_root = ui_srv.DATA_ROOT
    orig_prov = ui_srv.LLM_PROVIDER_FILE
    ui_srv.CHARACTERS_CONFIG_FILE = tmp_chars
    ui_srv.STATE_FILE = tmp_state
    ui_srv.DATA_ROOT = td_p
    ui_srv._affinity_pool.clear()
    ui_srv.affinity = aff_mod.Affinity(tmp_aff)
    ui_srv.LLM_PROVIDER_FILE = tmp_prov
    try:
        with TestClient(ui_srv.app) as client:
            # 角色 CRUD + 独立好感度分桶验证
            r_list = client.get("/api/characters")
            r_add = client.post("/api/characters", json={
                "name": "回归测试角色",
                "prompt": "这是一个用于自动化回归验证的测试角色提示词，长度超过二十字。",
                "activate": True,
            })
            new_id = r_add.json().get("id", "")
            # 新角色默认好感度应为 0（与 xiaoman 隔离）
            new_aff = client.get("/api/affinity").json()
            client.put("/api/affinity/level", json={"level": 5})
            r_upd = client.put(f"/api/characters/{new_id}", json={"name": "回归测试角色V2"})
            # 切回 xiaoman，验证其好感度未受新角色影响
            client.post("/api/characters/xiaoman/activate")
            xm_aff = client.get("/api/affinity").json()
            r_del = client.delete(f"/api/characters/{new_id}")
            check(
                "UI 独立角色 CRUD 与独立好感度隔离",
                r_list.status_code == 200
                and r_add.status_code == 200
                and r_upd.status_code == 200
                and r_del.status_code == 200
                and new_aff["level"] == 0
                and xm_aff["level"] != 5
                and r_del.json().get("characters", {}).get("activeId") == "xiaoman",
                f"new_char_init=L{new_aff['level']}, xiaoman_kept=L{xm_aff['level']}",
            )

            # 亲密度切档 + payload 实时联动 + X-Character-Id 头
            r_aff = client.put("/api/affinity/level", json={"level": 4})
            payload = ui_srv.prepare_llm_payload(
                {"messages": [{"role": "user", "content": "你好"}]},
                {"name": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "sk-test"},
            )
            _ep, hdrs = ui_srv.llm_completion_target({"base_url": "https://api.deepseek.com/v1", "api_key": "sk-test"})
            check(
                "UI /api/affinity/level + companion_context + X-Character-Id",
                r_aff.status_code == 200 and "「依恋」" in payload.get("companion_context", "") and hdrs.get("X-Character-Id") == "xiaoman",
                f"X-Character-Id={hdrs.get('X-Character-Id')}",
            )

            # ASR 动态热词提取验证
            ui_srv._hotwords_cache = ("", 0.0, [])
            hw = ui_srv.asr_hotwords()
            check("UI ASR 动态热词提取 (角色名+记忆用户名)", "高颖" in hw and "王苏" in hw, f"hotwords={hw}")

            # 一键备份导出 ZIP 验证（包含核心数据，排除 API Key）
            import io as _io, zipfile as _zf
            r_bak = client.get("/api/backup/export")
            names = []
            if r_bak.status_code == 200:
                with _zf.ZipFile(_io.BytesIO(r_bak.content), "r") as z:
                    names = z.namelist()
            check(
                "UI 一键导出备份 /api/backup/export (排除 API Key)",
                r_bak.status_code == 200
                and "config/characters.json" in names
                and "heygem-data/affinity.json" in names
                and not any("llm-provider" in n for n in names),
                f"files={len(names)} ({', '.join(names[:4])})",
            )

            # 音色路由（来自 ui/voices.py）
            r_v = client.get("/api/voices")
            check("UI 模块化路由 /api/voices", r_v.status_code == 200 and "voices" in r_v.json(), f"count={len(r_v.json().get('voices', []))}")

            # ASR 纠偏路由（来自 ui/asr_correct.py）短句直通检查
            r_asr = client.post("/api/asr-correct", json={"text": "嗯"})
            check("UI 模块化路由 /api/asr-correct", r_asr.status_code == 200 and r_asr.json().get("text") == "嗯", "short-circuit OK")

            # 浏览器关闭倒计时取消机制
            async def _test_grace() -> bool:
                ui_srv.SHUTDOWN_ON_CLOSE = True
                ui_srv._schedule_browser_close_shutdown()
                has_t = ui_srv._shutdown_timer_task is not None and not ui_srv._shutdown_timer_task.done()
                ui_srv._cancel_shutdown_timer()
                await asyncio.sleep(0)
                cleared_t = ui_srv._shutdown_timer_task is None
                ui_srv.SHUTDOWN_ON_CLOSE = False
                return has_t and cleared_t

            check("UI 浏览器刷新防误杀倒计时取消机制", asyncio.run(_test_grace()), "schedule -> cancel OK")
    finally:
        ui_srv.CHARACTERS_CONFIG_FILE = orig_chars
        ui_srv.STATE_FILE = orig_state
        ui_srv.DATA_ROOT = orig_data_root
        ui_srv._affinity_pool.clear()
        ui_srv._affinity_pool.update(orig_aff_pool)
        ui_srv.affinity = orig_aff
        ui_srv.LLM_PROVIDER_FILE = orig_prov

failed = [r for r in results if not r[1]]
print(f"\n=== 回归测试汇总: {len(results) - len(failed)}/{len(results)} PASSED ===")
if failed:
    sys.exit(1)
