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
    ROOT / "app/scripts/benchmark-realtime.py",
    ROOT / "app/ditto-talkinghead/inference.py",
    ROOT / "app/ditto-talkinghead/stream_pipeline_offline.py",
    ROOT / "app/ditto-talkinghead/core/atomic_components/writer.py",
    ROOT / "app/speech-to-speech/src/speech_to_speech/TTS/omnivoice_handler.py",
    ROOT / "app/speech-to-speech/src/speech_to_speech/pipeline/messages.py",
    ROOT / "app/speech-to-speech/src/speech_to_speech/api/openai_realtime/websocket_router.py",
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
    ROOT / "app/ui/static/studio.js",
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
    rst = af.reset()
    all_ok = (
        all_ok
        and rst["level"] == 0
        and rst["personaLevel"] == 0
        and rst["points"] == 0.0
        and rst["turns"] == 0
        and rst["days"] == 0
        and "刚开启对话" in af.opening_context()
    )
    check("Affinity 6 档切换、实时快照同步与彻底重置", all_ok, "L0~L5 + record_turn + reset 正常")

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

voice_spec = importlib.util.spec_from_file_location(
    "voice_prompt", ROOT / "app/speech-to-speech/src/speech_to_speech/LLM/voice_prompt.py"
)
voice_mod = importlib.util.module_from_spec(voice_spec)
voice_spec.loader.exec_module(voice_mod)
role = "阿宁\n【说话长度 · 硬性要求】\n习惯只说三个字。\n【输出格式】\n## Voice Rules\n说方言。"
for mode in ("voice-only", "digital-human"):
    rendered = dsh_srv.persona_for_output_mode(role + "\n" + voice_mod.VOICE_SYSTEM_PROMPT_TAIL, mode)
    check(f"角色篇幅与自定义章节保留 {mode}", rendered.startswith(role)
          and "Keep replies brief" not in rendered and "四到八句" not in rendered
          and ("七十二个字符" in rendered) == (mode == "digital-human"))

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
            # 按角色清空记忆：仅清 char_b，不影响 xiaoman
            dsh_srv._stores["char_b"].record("sess-b", "旧问题", "旧回答")
            dsh_srv.write_json(dsh_srv.char_session_path("char_b"), {"session_id": "sess-b", "event_count": 4, "history": []})
            dsh_srv.write_json(dsh_srv.seed_path("char_b").with_name("companion-history.json"), {"source": "sess-b", "events": [{"type": "user/message"}]})
            r_rst = dsh_client.post("/reset", headers={"X-Character-Id": "char_b"})
            facts_a_after = [f["value"] for f in dsh_client.get("/memory", headers={"X-Character-Id": "xiaoman"}).json()["facts"]]
            mem_b_after = dsh_client.get("/memory", headers={"X-Character-Id": "char_b"}).json()
            sess_b_after = dsh_srv.read_json(dsh_srv.char_session_path("char_b"))
            hist_b_after = dsh_srv.read_json(dsh_srv.seed_path("char_b").with_name("companion-history.json"))
            check(
                "DSH 按角色清空记忆不影响其他角色",
                r_rst.status_code == 200
                and facts_a_after == ["高颖专属记忆"]
                and mem_b_after["facts"] == []
                and mem_b_after["stats"]["total"] == 0
                and dsh_srv.recovery_candidates(sess_b_after) == []
                and hist_b_after.get("events") == [],
                f"B_facts={mem_b_after['facts']}, B_turns={mem_b_after['stats']['total']}, A_kept={facts_a_after}",
            )
    finally:
        dsh_srv._cfg = orig_cfg
        dsh_srv._stores = orig_stores
        dsh_srv._store = orig_store

# 5c. 两类事实各自排序、限量，重新打开数据库后仍尊重手动修改和删除。
with tempfile.TemporaryDirectory() as td:
    path = Path(td) / "facts.sqlite"
    store = MemoryStore(path, None)
    store.save_fact("称呼", "小林", manual=True)
    retained = []
    for number in range(1, 101):
        store.save_fact(f"测试{number}", "普通事实")
        if number in (39, 40, 100):
            retained.append(store.confirmed_facts() == ["称呼：小林"])
    store = MemoryStore(path, None)
    check("确认记忆不被自动事实挤出", all(retained) and store.confirmed_facts() == ["称呼：小林"])
    store.save_fact("称呼", "阿林", manual=True)
    store.save_fact("称呼", "过时的称呼")
    updated = store.confirmed_facts() == ["称呼：阿林"] and "称呼" not in store.context("称呼")
    store.delete_fact(next(row["id"] for row in store.facts() if row["key"] == "称呼"))
    store.save_fact("称呼", "过时的称呼")
    check("手动更正和删除不被自动提取覆盖", updated and not store.confirmed_facts() and "称呼" not in store.context("称呼"))
    for number in range(41):
        store.save_fact(f"确认{number}", "已确认", manual=True)
    check("手动与自动事实各自保留最近40条",
          store.confirmed_facts() == [f"确认{i}：已确认" for i in range(40, 0, -1)]
          and store.context("测试").count("普通事实") == 40)

    history = Path(td) / "history.json"
    events = [
        {"type": "user/message", "data": {"id": "test-1", "content": [{"type": "text", "text": "你好"}]}},
        {"type": "assistant/message", "data": {"content": [{"type": "text", "text": "早上好"}]}},
        {"type": "turn/end", "data": {"reason": {"kind": "completed"}}},
    ]
    history.write_text(json.dumps({"source": "session", "events": events}), encoding="utf8")
    store.import_history(history)
    store.import_history(history)
    with store.connect() as db:
        check("历史批量导入去重", tuple(db.execute("SELECT COUNT(*), SUM(extracted) FROM turns").fetchone()) == (1, 1))
    for i in range(20):
        store.save_fact(f"长文本{i}", "文" * 490)
    memory_payload = json.loads(store.context("测试").split("\n", 1)[1])
    check("长记忆按完整事实截断", 0 < len(memory_payload["facts"]) < 20)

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
            raw = "这是一个用于自动化回归验证的测试角色提示词，长度超过二十字。"
            r_upd = client.put(f"/api/characters/{new_id}", json={"name": "回归测试角色V2",
                "prompt": raw + "\n【台词示例】\n你好", "profile": {"raw": raw, "examples": "你好"}})
            edited = next(c for c in client.get("/api/characters").json()["items"] if c["id"] == new_id)
            check("角色示例与上一版恢复数据", edited["profile"]["examples"] == "你好" and edited["previous"]["system_prompt"] == raw)
            stale = {"messages": [{"role": "system", "content": "启动时的旧角色"},
                                  {"role": "assistant", "content": "旧对话"},
                                  {"role": "system", "content": "残留的第二段旧设定"},
                                  {"role": "user", "content": "你是谁？"},
                                  {"role": "user", "content": "Please reply to my message in zh."}]}
            role = ui_srv.active_role_snapshot()
            prepared = ui_srv.prepare_llm_payload(stale, {"model": "test"}, role=role)
            messages = [dsh_srv.ChatMessage(**msg) for msg in prepared["messages"]]
            check("切换后忽略管线旧人设和旧回复", role[0] == new_id
                  and dsh_srv.split_messages(messages) == (edited["prompt"], "你是谁？")
                  and "旧对话" not in str(prepared["messages"]))
            # 切回 xiaoman，验证其好感度未受新角色影响
            # 同时在临时角色上验证 /api/reset 完整清零好感度与缓存，且不污染 xiaoman
            ui_srv.current_affinity(new_id).record_turn()
            ui_srv._active_scene = {"summary": "测试画面", "used_turns": 1}
            from unittest.mock import patch as _patch, AsyncMock as _AsyncMock
            class _FakeResetResp:
                status_code = 200
                is_success = True
                content = b'{"ok": true, "session_id": "", "character": "tmp"}'
                def json(self):
                    return {"ok": True, "session_id": "", "character": new_id}
            class _FakeAsyncClient:
                def __init__(self, *a, **kw): pass
                async def __aenter__(self): return self
                async def __aexit__(self, *a): pass
                async def post(self, url, headers=None):
                    assert headers and headers.get("X-Character-Id") == new_id
                    return _FakeResetResp()
            r_mismatch = client.post("/api/reset", headers={"X-Character-Id": "xiaoman"})
            with _patch.object(ui_srv.httpx, "AsyncClient", _FakeAsyncClient):
                r_ui_rst = client.post("/api/reset", headers={"X-Character-Id": new_id})
            rst_aff = r_ui_rst.json().get("affinity", {}) if r_ui_rst.status_code == 200 else {}
            check(
                "UI /api/reset 按角色清零好感度与缓存并校验角色一致",
                r_mismatch.status_code == 409
                and r_ui_rst.status_code == 200
                and rst_aff.get("level") == 0
                and rst_aff.get("turns") == 0
                and rst_aff.get("days") == 0
                and ui_srv._active_scene is None,
                f"mismatch={r_mismatch.status_code}, reset_turns={rst_aff.get('turns')}",
            )
            client.post("/api/characters/xiaoman/activate")
            check("在途请求保持原角色，下一轮跟随新角色",
                  ui_srv.llm_completion_target({}, char_id=role[0])[1]["X-Character-Id"] == new_id
                  and ui_srv.prepare_llm_payload(stale, {})["messages"][0]["content"] == ui_srv.current_system_prompt()
                  and ui_srv.active_role_snapshot()[0] == "xiaoman")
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
            r_dis = client.put("/api/affinity/enabled", json={"enabled": False})
            payload_dis = ui_srv.prepare_llm_payload(
                {"messages": [{"role": "user", "content": "你好"}]},
                {"name": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "sk-test"},
            )
            r_en = client.put("/api/affinity/enabled", json={"enabled": True})
            check(
                "UI /api/affinity/enabled 按角色开关亲近度注入",
                r_dis.status_code == 200 and r_dis.json().get("enabled") is False
                and payload_dis.get("companion_context") == ""
                and r_en.status_code == 200 and r_en.json().get("enabled") is True,
                "disable->empty context, re-enable OK",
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

            # Two utterances in the same clip, followed by a separately rendered clip.
            import base64
            from unittest.mock import patch, AsyncMock

            async def _test_subtitle_clock():
                replies = [{"type": "session.created"}, {"type": "response.created"}]
                for sentence, samples in [("在。", 4000), ("你说吧。", 16000), ("明天见！", 16000)]:
                    replies += [{"type": "response.output_audio.delta", "sentence_text": sentence,
                                 "delta": base64.b64encode(bytes(samples * 2)).decode()},
                                {"type": "response.audio.sentence_end"}]
                replies.append({"type": "response.done"})
                received = {}
                done = asyncio.Event()
                class Upstream:
                    async def __aenter__(self): return self
                    async def __aexit__(self, *args): pass
                    async def send(self, raw):
                        assert json.loads(raw)["session"]["instructions"] == ui_srv.current_system_prompt()
                    async def recv(self):
                        if not replies:
                            await asyncio.Event().wait()
                        return json.dumps(replies.pop(0))

                async def receive(payload):
                    if payload["type"] == "lipsync.done":
                        received[payload["segment"]] = payload["cues"]
                        if len(received) == 2:
                            done.set()

                async def render(audio, text, notify, segment, final):
                    await notify({"type": "lipsync.done", "segment": segment})

                browser = AsyncMock()
                browser.query_params = {"client_id": "subtitle-test"}
                browser.send_json.side_effect = receive
                async def disconnect():
                    await asyncio.wait_for(done.wait(), 3)
                    raise ui_srv.WebSocketDisconnect()
                browser.receive_json.side_effect = disconnect
                with (
                    patch.object(ui_srv.websockets, "connect", return_value=Upstream()),
                    patch.object(ui_srv, "wait_for_realtime_slot", return_value=True),
                    patch.object(ui_srv, "STREAM_SEGMENTS", True),
                    patch.object(ui_srv, "lipsync_enabled", return_value=True),
                    patch.object(ui_srv, "save_response_audio", return_value=td_p / "mock.wav"),
                    patch.object(ui_srv, "render_selected_lipsync", new=render),
                ):
                    await ui_srv.chat_socket(browser)
                return received == {0: [{"start": 0, "text": "在。"}, {"start": 0.25, "text": "你说吧。"}],
                                    1: [{"start": 0, "text": "明天见！"}]}

            check("字幕随实际 PCM 分段，合并短句后下一段从零开始", asyncio.run(_test_subtitle_clock()))

            # 打断立即中止验证：Ditto /easy/cancel 向 worker 发 cancel 指令，且 OmniVoice TTS 立刻停止后续分段
            import io as _cio
            ditto_spec = importlib.util.spec_from_file_location("ditto_srv", ROOT / "app/ditto-server/server.py")
            ditto_srv = importlib.util.module_from_spec(ditto_spec)
            ditto_spec.loader.exec_module(ditto_srv)

            class _FakeWorkerProc:
                def __init__(self):
                    self.stdin = _cio.StringIO()
                def poll(self):
                    return None

            fake_proc = _FakeWorkerProc()
            ditto_srv._worker_proc = fake_proc
            ditto_srv._active_task_code = "job-active-1"
            ditto_srv._tasks["job-active-1"] = {"code": "job-active-1", "status": 1}
            ditto_srv._tasks["job-queued-2"] = {"code": "job-queued-2", "status": 1}
            c1 = ditto_srv.cancel("job-active-1")
            c2 = ditto_srv.cancel("job-queued-2")
            sent_cmd = json.loads(fake_proc.stdin.getvalue().strip()) if fake_proc.stdin.getvalue().strip() else {}
            check(
                "Ditto /easy/cancel 立即通知 worker 中止在途任务并移除排队任务",
                c1["cancelled"] and c2["cancelled"]
                and sent_cmd == {"cmd": "cancel", "code": "job-active-1"}
                and "job-queued-2" not in ditto_srv._tasks,
                f"ipc={sent_cmd}",
            )

            sys.path.insert(0, str(ROOT / "app/speech-to-speech/src"))
            import queue as _q
            import threading as _th
            import types as _types
            import numpy as _np
            from speech_to_speech.pipeline.cancel_scope import CancelScope
            from speech_to_speech.TTS.omnivoice_handler import OmniVoiceTTSHandler

            cs = CancelScope()
            gen = cs.generation
            tts_h = OmniVoiceTTSHandler(
                _th.Event(),
                _q.Queue(),
                _q.Queue(),
                setup_kwargs={"should_listen": _th.Event(), "cancel_scope": cs},
            )
            called_segs: list[str] = []
            def _fake_synth(seg: str):
                called_segs.append(seg)
                cs.cancel()  # 第一句合成期间触发打断，应丢弃第一句且不再合成后续句
                return _np.zeros(3200, dtype=_np.int16)
            tts_h._synthesize = _fake_synth
            out_items = list(tts_h.process(_types.SimpleNamespace(
                text="第一句话足够长用来测试打断。第二句话不应该被继续合成。第三句话也绝不能再合成。",
                cancel_generation=gen,
                response=None,
                runtime_config=None,
                turn_id=None,
                turn_revision=0,
            )))
            check(
                "OmniVoice TTS 打断后立刻丢弃过期音频并停止后续分段合成",
                len(called_segs) == 1 and out_items == [],
                f"synthesized={len(called_segs)}, yielded={len(out_items)}",
            )

            # 流式 /media/live 归档交接零断流验证
            orig_out_video = ui_srv.OUTPUT_VIDEO_ROOT
            ui_srv.OUTPUT_VIDEO_ROOT = td_p / "out_video"
            try:
                tc = "livehandoff001"
                src_live = td_p / f"{tc}-r.mp4"
                payload_bytes = b"ftypmp42" + b"X" * 16384
                src_live.write_bytes(payload_bytes)
                ui_srv.live_jobs[tc] = src_live
                archived = ui_srv.archive_heygem_result(src_live, tc, keep_source=True)
                ui_srv.rendered_jobs[tc] = archived
                src_live.unlink(missing_ok=True)
                ui_srv.live_jobs.pop(tc, None)
                r_live = client.get(f"/media/live/{tc}")
                check(
                    "UI /media/live 归档交接不断流且重播可用",
                    r_live.status_code == 200 and r_live.content == payload_bytes and archived.exists(),
                    f"status={r_live.status_code}, bytes={len(r_live.content)}",
                )
            finally:
                ui_srv.rendered_jobs.pop("livehandoff001", None)
                ui_srv.live_jobs.pop("livehandoff001", None)
                ui_srv.OUTPUT_VIDEO_ROOT = orig_out_video

            # StreamSDK.cancel() 与 FragmentWriter.abort() 离线安全退出验证
            ditto_overlay = ROOT / "runtime" / "ditto-overlay"
            if ditto_overlay.is_dir() and str(ditto_overlay) not in sys.path:
                sys.path.insert(0, str(ditto_overlay))
            sys.path.insert(0, str(ROOT / "app/ditto-talkinghead"))
            from core.atomic_components.writer import FragmentWriter
            from stream_pipeline_offline import StreamSDK

            fw = FragmentWriter(str(td_p / "aborted.mp4"), str(td_p / "none.wav"))
            fw.abort()  # 未启动时调用不抛错
            fake_sdk = object.__new__(StreamSDK)
            fake_sdk.cancelled = False
            fake_sdk.stop_event = _th.Event()
            for qname in ("audio2motion_queue", "motion_stitch_queue", "warp_f3d_queue", "decode_f3d_queue", "putback_queue", "writer_queue"):
                q = _q.Queue(maxsize=2)
                q.put("dummy")
                setattr(fake_sdk, qname, q)
            fake_sdk.cancel()
            check(
                "Ditto StreamSDK.cancel() 与 FragmentWriter.abort() 安全唤醒并退出",
                fake_sdk.cancelled is True
                and fake_sdk.stop_event.is_set()
                and fake_sdk.writer_queue.get_nowait() is None,
                "queues unblocked + abort OK",
            )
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
