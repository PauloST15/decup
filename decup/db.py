"""Banco do Decup (SQLite em <projeto>/Trabalho/Decup/decup.sqlite). Contrato comum entre motor e interface."""
import json
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS photo (
  id INTEGER PRIMARY KEY,
  path TEXT UNIQUE NOT NULL,          -- caminho absoluto do original (nunca alterado)
  name TEXT NOT NULL,
  taken_at REAL,                      -- epoch com subsegundos (EXIF)
  width INTEGER, height INTEGER,      -- já com a orientação aplicada
  orientation INTEGER,
  thumb_path TEXT,                    -- JPEG ~400 px (cache)
  preview_path TEXT,                  -- JPEG ~1600 px (cache)
  sharp_global REAL,                  -- nitidez da imagem inteira (Laplaciano normalizado)
  sharp_subject REAL,                 -- nitidez do assunto (maior rosto ou região saliente)
  exposure_clip_hi REAL,              -- fração de pixels estourados
  exposure_clip_lo REAL,              -- fração de pixels sem detalhe nas sombras
  aesthetic REAL,                     -- nota estética 0-10
  n_faces INTEGER DEFAULT 0,
  eyes_closed_any INTEGER DEFAULT 0,  -- algum rosto relevante com olhos fechados
  smile REAL,                         -- média de sorriso dos rostos relevantes 0-1
  quality REAL,                       -- nota final 0-100
  group_id INTEGER,                   -- grupo de duplicadas/rajada (NULL = sozinha)
  group_rank INTEGER,                 -- 1 = melhor do grupo
  category TEXT,                      -- highlight|selected|duplicate|blurred|closed_eyes|unrated (decisão da IA ou do usuário)
  ai_category TEXT,                   -- decisão original da IA (para comparar)
  rating INTEGER DEFAULT 0,           -- 0-5
  label TEXT,                         -- Red|Yellow|Green|Blue|Purple|NULL
  my_selection INTEGER DEFAULT 0,     -- "Minha seleção" (tecla d)
  rejected INTEGER DEFAULT 0,
  reviewed INTEGER DEFAULT 0,
  analyzed_at REAL,
  error TEXT
);
CREATE INDEX IF NOT EXISTS photo_taken ON photo(taken_at);
CREATE INDEX IF NOT EXISTS photo_group ON photo(group_id);
CREATE TABLE IF NOT EXISTS face (
  id INTEGER PRIMARY KEY,
  photo_id INTEGER NOT NULL REFERENCES photo(id) ON DELETE CASCADE,
  x REAL, y REAL, w REAL, h REAL,     -- caixa normalizada 0-1 na imagem orientada
  eye_open_l REAL, eye_open_r REAL,   -- 0 fechado .. 1 aberto
  eyes_closed INTEGER DEFAULT 0,
  smile REAL,
  sharpness REAL,
  blurred INTEGER DEFAULT 0,
  relevant INTEGER DEFAULT 1,
  crop_path TEXT                      -- recorte do rosto (cache) para o painel de rostos
);
CREATE INDEX IF NOT EXISTS face_photo ON face(photo_id);
CREATE TABLE IF NOT EXISTS grp (id INTEGER PRIMARY KEY, size INTEGER, best_photo_id INTEGER);
CREATE TABLE IF NOT EXISTS embedding (photo_id INTEGER PRIMARY KEY, vec BLOB);
CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY, ts REAL, batch TEXT, photo_id INTEGER, field TEXT, old TEXT, new TEXT
);
"""
EDITABLE = {"category", "rating", "label", "my_selection", "rejected", "reviewed"}


def connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
    con.commit()
    return con


def get_meta(con, key, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row and row["value"] is not None and key != "schema_version" else (
        row["value"] if row else default)


def set_meta(con, key, value):
    con.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)))
    con.commit()


def edit_photos(con, changes, batch=None):
    """changes: [(photo_id, field, new_value)]. Grava histórico para desfazer. Só campos de EDITABLE."""
    batch = batch or f"b{time.time():.6f}"
    ts = time.time()
    for pid, field, new in changes:
        if field not in EDITABLE:
            raise ValueError(f"campo não editável: {field}")
        old = con.execute(f"SELECT {field} FROM photo WHERE id=?", (pid,)).fetchone()
        if old is None:
            continue
        con.execute("INSERT INTO history(ts, batch, photo_id, field, old, new) VALUES(?,?,?,?,?,?)",
                    (ts, batch, pid, field, json.dumps(old[0]), json.dumps(new)))
        con.execute(f"UPDATE photo SET {field}=? WHERE id=?", (new, pid))
    con.commit()
    return batch


def undo_last(con):
    row = con.execute("SELECT batch FROM history ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return 0
    rows = con.execute("SELECT id, photo_id, field, old FROM history WHERE batch=? ORDER BY id DESC",
                       (row["batch"],)).fetchall()
    for r in rows:
        con.execute(f"UPDATE photo SET {r['field']}=? WHERE id=?", (json.loads(r["old"]), r["photo_id"]))
    con.execute("DELETE FROM history WHERE batch=?", (row["batch"],))
    con.commit()
    return len(rows)
