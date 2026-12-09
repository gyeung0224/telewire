# This module is for online translation editing.

import os, csv, time, shutil
from dataclasses import dataclass
from typing import List
from pathlib import Path

CURATED_CSV = os.getenv("TCA_CHANNEL_CSV", "./tca/channels.csv")

@dataclass
class TranslationRow:
    id: str
    handle: str
    translation: str
    importance: str  # "1" for important, "0" for not important

# Load channels.csv as a list of tuples
def load_translation_rows() -> List[TranslationRow]:
    rows: List[TranslationRow] = []
    try:
        with open(CURATED_CSV, newline='', encoding="utf-8") as f:
            reader = csv.reader(f)
            for parts in reader:
                if not parts or parts[0].startswith("#"):
                    continue
                id = parts[0].strip() if len(parts) > 0 else ""
                handle = parts[1].strip() if len(parts) > 1 else ""
                translation = parts[2].strip() if len(parts) > 2 else ""
                importance = "1" if len(parts) > 3 and parts[3].strip().lower() == "1" else "0"
                if (id or handle):
                    rows.append(TranslationRow(id, handle, translation, importance))
    except FileNotFoundError:
        pass
    return rows

def save_translation_rows(rows: List[TranslationRow]) -> None:
    path = Path(CURATED_CSV)
    timestamp = time.strftime('%Y%m%d-%H%M%S')
    bk_dir = path.parent / "channels_bk"
    bk_dir.mkdir(parents=True, exist_ok=True)
    bak = bk_dir / f"{path.name}.bak-{timestamp}"
    
    tmp = path.with_suffix(path.suffix + ".tmp")
    
    # Just to test that we can back up here
    if path.exists():
        try:
            shutil.copy2(path,bak)
        except Exception as e:
            print(f"[warn] Failed to craete backup {bak}: {e}")
    # write temp
    try:
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            for r in rows:
                w.writerow([r.id, r.handle, r.translation, str(r.importance)])
    # atomic replace
        tmp.replace(path)
    
    except Exception as e:
        if tmp.exists():
            tmp.unlink()
        raise e

def upsert_translation_row(id: str, handle: str, translation: str, importance: str) -> bool:
    id = (id or "").strip()
    handle = (handle or "").strip()
    translation = (translation or "").strip()
    importance = (importance or "0").strip()
    if not (id or handle):
        return False
    rows = load_translation_rows()
    changed = False
    found = False
    for r in rows:
        if r.id.lower() == id.lower() and r.handle.lower() == handle.lower():
            found = True
            if r.translation != translation or r.importance != importance:
                r.translation = translation
                r.importance = importance
                changed = True
            break
    if not found:
        rows.append(TranslationRow(id, handle, translation, importance))
        changed = True
    if changed:
        save_translation_rows(rows)
    return changed

def delete_translation_row(handle: str) -> bool:
    handle = (handle or "").strip()
    if not handle:
        return False
    rows = load_translation_rows()
    new_rows = [r for r in rows if not r.handle.lower() == handle.lower()]
    if len(new_rows) == len(rows):
        return False
    save_translation_rows(new_rows)
    return True