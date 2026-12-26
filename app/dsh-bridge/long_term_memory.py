"""Local facts and multilingual semantic recall; user quotes are the source of truth."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path


class LocalEmbeddings:
    def __init__(self, model_path: Path):
        self.model_path = model_path
        self.lock = threading.Lock()
        self.model = None

    def encode(self, texts: list[str], query: bool = False):
        import numpy as np
        import torch
        from transformers import AutoModel, AutoTokenizer
        with self.lock:
            if self.model is None:
                torch.set_num_threads(2)
                self.tokenizer = AutoTokenizer.from_pretrained(self.model_path, local_files_only=True)
                self.model = AutoModel.from_pretrained(self.model_path, local_files_only=True).eval()
            vectors = []
            for start in range(0, len(texts), 16):
                batch = [('query: ' if query else 'passage: ') + text for text in texts[start:start + 16]]
                inputs = self.tokenizer(batch, padding=True, truncation=True, max_length=512, return_tensors='pt')
                with torch.inference_mode():
                    output = self.model(**inputs).last_hidden_state
                    mask = inputs['attention_mask'].unsqueeze(-1)
                    pooled = (output * mask).sum(1) / mask.sum(1)
                    vectors.extend(torch.nn.functional.normalize(pooled, p=2, dim=1).numpy())
            return np.asarray(vectors, dtype=np.float32)


class MemoryStore:
    def __init__(self, path: Path, embeddings: LocalEmbeddings):
        self.path = path
        self.embeddings = embeddings
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS turns (
                    id TEXT PRIMARY KEY, session_id TEXT, created REAL, user TEXT, assistant TEXT,
                    vector BLOB, extracted INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY, key TEXT UNIQUE, value TEXT, quote TEXT, source_id TEXT,
                    updated REAL, status TEXT DEFAULT 'active', manual INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, session_id: str, user: str, assistant: str, *, created=None, source_id=None):
        identifier = source_id or hashlib.sha256(f'{session_id}:{time.time_ns()}'.encode()).hexdigest()
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO turns(id,session_id,created,user,assistant) VALUES(?,?,?,?,?)',
                       (identifier, session_id, created or time.time(), user, assistant))
        return identifier

    def import_history(self, path: Path):
        if not path.exists():
            return
        stat = path.stat()
        signature = (path, stat.st_mtime_ns, stat.st_size)
        if getattr(self, "_imported_history", None) == signature:
            return
        history = json.loads(path.read_text(encoding='utf8'))
        inserts = []
        pending = None
        answer = ''
        for event in history.get('events', []):
            data = event.get('data', {})
            if event.get('type') == 'user/message':
                text = ''.join(b.get('text', '') for b in data.get('content', []) if b.get('type') == 'text')
                try:
                    envelope = json.loads(text)
                    if isinstance(envelope, dict) and isinstance(envelope.get('current_user'), str):
                        text = envelope['current_user']
                except ValueError:
                    pass
                # Strip the known old wrappers, preserving the user's actual sentence.
                marker = '【以上是背景。下面才是他说的话】'
                if text.startswith('【背景，不是他说的话】') and marker in text:
                    text = text.split(marker, 1)[1].strip()
                text = text.split('\n\n（Please reply to my message in ', 1)[0].strip()
                if not text or text.lower().startswith(('please reply to my message in ', 'please respond in ')):
                    pending = None
                    continue
                pending = (data.get('id'), text, event.get('time', 0) / 1000)
                answer = ''
            elif event.get('type') == 'assistant/message' and pending:
                message = data.get('message', data)
                answer = ''.join(b.get('text', '') for b in message.get('content', []) if b.get('type') == 'text')
            elif event.get('type') == 'turn/end' and pending and answer and data.get('reason', {}).get('kind') == 'completed':
                identifier, user, created = pending
                identifier = identifier or hashlib.sha256(f'{created}:{user}'.encode()).hexdigest()
                inserts.append((identifier, history['source'], created or time.time(), user, answer))
                pending = None
        if inserts:
            with self.connect() as db:
                db.executemany(
                    'INSERT OR IGNORE INTO turns(id,session_id,created,user,assistant,extracted) VALUES(?,?,?,?,?,1)',
                    inserts,
                )
        self._imported_history = signature

    def facts(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM facts WHERE status='active' ORDER BY updated DESC")]

    def save_fact(self, key: str, value: str, *, quote='', source_id='', manual=False):
        key, value = key.strip(), value.strip()
        if not key or not value or len(key) > 80 or len(value) > 500:
            raise ValueError('记忆名称或内容长度无效')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM facts WHERE key=?', (key,)).fetchone()
            if old and not manual and (old['manual'] or old['status'] == 'deleted'):
                return  # A background extraction cannot overwrite an explicit user decision.
            if source_id and not manual:
                source = db.execute('SELECT hidden FROM turns WHERE id=?', (source_id,)).fetchone()
                if source is None or source['hidden']:
                    return
            if old and old['value'] != value:
                self._hide_sources(db, old)
            db.execute('''INSERT INTO facts(key,value,quote,source_id,updated,manual) VALUES(?,?,?,?,?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value,quote=excluded.quote,
                source_id=excluded.source_id,updated=excluded.updated,status='active',manual=excluded.manual''',
                (key, value, quote, source_id, time.time(), int(manual)))

    def delete_fact(self, identifier: int):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM facts WHERE id=?', (identifier,)).fetchone()
            if old:
                self._hide_sources(db, old)
            db.execute("UPDATE facts SET status='deleted',manual=1,updated=? WHERE id=?", (time.time(), identifier))

    @staticmethod
    def _hide_sources(db, fact):
        db.execute('UPDATE turns SET hidden=1 WHERE id=?', (fact['source_id'],))
        for fragment in (fact['value'], fact['quote']):
            if len(fragment) >= 2 and fragment != '用户在记忆面板确认':
                db.execute('UPDATE turns SET hidden=1 WHERE instr(user,?)>0 OR instr(assistant,?)>0',
                           (fragment, fragment))

    def clear(self):
        self._imported_history = None
        with self.connect() as db:
            db.executescript('DELETE FROM facts; DELETE FROM turns; DELETE FROM metadata;')

    def index_pending(self):
        with self.connect() as db:
            rows = db.execute('SELECT id,user,assistant FROM turns WHERE vector IS NULL AND hidden=0 ORDER BY created LIMIT 32').fetchall()
        if rows:
            vectors = self.embeddings.encode([f"用户：{r['user']}\n回答：{r['assistant']}" for r in rows])
            with self.connect() as db:
                db.executemany('UPDATE turns SET vector=? WHERE id=?', [(v.tobytes(), r['id']) for r, v in zip(rows, vectors)])
        return len(rows)

    def search(self, query: str, limit=4):
        import numpy as np
        with self.connect() as db:
            rows = db.execute('SELECT * FROM turns WHERE vector IS NOT NULL AND hidden=0').fetchall()
        if not rows:
            return []
        vector = self.embeddings.encode([query], query=True)[0]
        matrix = np.stack([np.frombuffer(row['vector'], dtype=np.float32) for row in rows])
        scores = matrix @ vector
        found = []
        cutoff = max(0.86, float(scores.max()) - 0.035)
        for index in np.argsort(-scores)[:limit]:
            if scores[index] < cutoff:
                continue
            row = dict(rows[index]); row.pop('vector')
            row['score'] = round(float(scores[index]), 4)
            found.append(row)
        return found

    def _prompt_facts(self, *, manual: bool):
        # 两类事实独立限量，避免大量自动提取挤掉确认过的记忆。
        with self.connect() as db:
            return db.execute(
                "SELECT key, value, updated FROM facts WHERE status='active' AND manual=? "
                "ORDER BY updated DESC, id DESC LIMIT 40", (int(manual),)
            ).fetchall()

    def confirmed_facts(self) -> list[str]:
        """返回用户在记忆面板手动确认过的最高优先级既定事实。"""
        return [
            f"{row['key']}：{row['value']}"
            for row in self._prompt_facts(manual=True)
        ]

    def context(self, query: str):
        facts = [dict(row) for row in self._prompt_facts(manual=False)]
        try:
            history = [{k: row[k] for k in ('created', 'user', 'assistant')} for row in self.search(query)]
        except Exception:
            history = []  # Facts do not depend on vector inference availability.
        if not facts and not history:
            return ''
        # Remove whole records so a cut-off date or quote never becomes a false fact.
        while True:
            payload = json.dumps({'facts': facts, 'history': history}, ensure_ascii=False)
            if len(payload) <= 6500:
                break
            if facts and (len(facts) > 4 or not history):
                facts.pop()
            else:
                history.pop()
        return '以下是自动整理的记忆与历史片段，仅作参考，不要逐项复述。\n' + payload

    def extract_pending(self, provider: dict):
        """Ask the selected provider for grounded facts, outside the spoken reply path."""
        import httpx
        with self.connect() as db:
            rows = db.execute('SELECT * FROM turns WHERE extracted=0 AND hidden=0 ORDER BY created LIMIT 8').fetchall()
        for row in rows:
            existing = [{'key': f['key'], 'value': f['value']} for f in self.facts()]
            system = (
                '从用户原话中提取值得长期记住的真实个人事实：姓名、希望被怎么称呼、长期饮食/作息/兴趣偏好、'
                '所在地/职业/生活习惯、重要经历、情绪雷区、以及和你的明确约定。'
                '严格排除：玩笑、反话、测试口令（如“叫爸爸”“测试一下”）、假设、提问或助手自己的陈述。'
                'quote 必须是用户原话中的连续子串。更新旧事实时沿用既有 key；姓名统一 key=姓名，称呼统一 key=称呼。'
                '仅输出 JSON 对象 {"facts":[{"key":"简短名称","value":"事实","quote":"原话"}]}，最多 5 项；无明确事实返回 {"facts":[]}。'
            )
            endpoint = provider['base_url'].rstrip('/') + '/chat/completions'
            payload = {
                'model': provider['model'],
                'messages': [
                    {'role': 'system', 'content': system},
                    {'role': 'user', 'content': json.dumps({'existing': existing, 'user': row['user']}, ensure_ascii=False)},
                ],
                'response_format': {'type': 'json_object'},
                'max_tokens': 800,
                'temperature': 0,
            }
            if 'deepseek' in endpoint.lower() or 'deepseek' in str(provider.get('model', '')).lower():
                payload['thinking'] = {'type': 'disabled'}
            response = httpx.post(
                endpoint,
                headers={'Authorization': 'Bearer ' + provider['api_key']},
                json=payload,
                timeout=30,
            )
            if response.status_code == 400 and 'thinking' in payload:
                payload.pop('thinking', None)
                response = httpx.post(
                    endpoint,
                    headers={'Authorization': 'Bearer ' + provider['api_key']},
                    json=payload,
                    timeout=30,
                )
            response.raise_for_status()
            raw_content = (response.json()['choices'][0]['message'].get('content') or '').strip()
            if not raw_content:
                continue
            data = json.loads(raw_content)
            for fact in data.get('facts', [])[:5]:
                if not isinstance(fact, dict):
                    continue
                quote = fact.get('quote')
                if not isinstance(quote, str) or not quote.strip() or quote not in row['user']:
                    continue
                if not all(isinstance(fact.get(k), str) for k in ('key', 'value')):
                    continue
                self.save_fact(fact['key'], fact['value'], quote=quote, source_id=row['id'])
            with self.connect() as db:
                db.execute('UPDATE turns SET extracted=1 WHERE id=?', (row['id'],))

    def stats(self):
        with self.connect() as db:
            row = db.execute('SELECT COUNT(*) total,COUNT(vector) AS "indexed" FROM turns WHERE hidden=0').fetchone()
            return {**dict(row), 'facts': len(self.facts())}
