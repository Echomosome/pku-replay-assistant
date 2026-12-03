import json
import os
import tempfile
import threading
import uuid
from pathlib import Path
from .model import Conflict, file_key, validate_document


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def read(self, key):
        with self.lock:
            p = self.root / (file_key(key) + ".json")
            return json.loads(p.read_text("utf-8")) if p.exists() else None

    def save(self, doc, revision):
        clean = validate_document(doc)
        with self.lock:
            old = self.read(clean["lesson_key"])
            current = old.get("revision", 0) if old else 0
            if revision != current:
                raise Conflict("字幕已在其他页面或任务中更新，请重新载入；当前编辑未覆盖已保存内容。")
            clean["revision"] = current + 1
            # Never retain AI notes after edits unless their exact source hash still matches.
            from .model import source_hash
            if old and old.get("notes", {}).get("source_hash") == source_hash(clean):
                clean["notes"] = old["notes"]
            self._write(clean["lesson_key"], clean)
            return clean

    def save_notes(self, key, notes, expected_hash):
        with self.lock:
            doc = self.read(key)
            from .model import source_hash
            if not doc or source_hash(doc) != expected_hash:
                raise Conflict("生成期间字幕发生变化；笔记未覆盖，请对新字幕重新整理。")
            doc["notes"] = notes
            doc["revision"] += 1
            self._write(key, doc)
            return doc

    def review(self, key, run_id, cue_id, decision, revision):
        from .review import apply_review
        with self.lock:
            doc = self.read(key)
            if not doc:
                from .model import UserError
                raise UserError('当前没有字幕。')
            if isinstance(revision, bool) or not isinstance(revision, int) or doc['revision'] != revision:
                raise Conflict('字幕版本已经变化，请重新载入后处理建议。')
            return self.save(apply_review(doc, run_id, cue_id, decision), revision)

    def archive_reviews(self, key, revision):
        from .model import UserError
        with self.lock:
            doc = self.read(key)
            if not doc:
                raise UserError('当前没有字幕。')
            if isinstance(revision, bool) or not isinstance(revision, int) or doc['revision'] != revision:
                raise Conflict('字幕版本已经变化，请重新载入后归档。')
            runs = doc.get('refinements', [])
            retained = [r for r in runs if any(i['status'] == 'pending' for i in r['items'])]
            count = len(runs) - len(retained)
            if not count:
                raise UserError('没有可归档的已处理批次。请先接受或拒绝待处理建议。')
            directory = self.root.parent / 'review-archives'
            directory.mkdir(exist_ok=True)
            path = directory / f'{file_key(key)}-r{revision}-{uuid.uuid4().hex[:10]}.json'
            # The complete original document is durably archived before any history is removed.
            with path.open('x', encoding='utf-8') as f:
                json.dump(doc, f, ensure_ascii=False, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            updated = dict(doc)
            updated['refinements'] = retained
            saved = self.save(updated, revision)
            return {'document': saved, 'archived_runs': count, 'archive_file': str(path.resolve())}

    def _write(self, key, value):
        p = self.root / (file_key(key) + ".json")
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.root, delete=False) as f:
            json.dump(value, f, ensure_ascii=False, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, p)
