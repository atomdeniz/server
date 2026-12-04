#!/usr/bin/env python3
import sqlite3
import sys
import time

SETTINGS = [("allowRegistration", "security"), ("allowRegistration", "oauth")]


def main() -> int:
    db = sys.argv[1]
    deadline = time.time() + 60
    while True:
        try:
            conn = sqlite3.connect(db, timeout=30)
            found = conn.execute(
                "SELECT count(*) FROM Config WHERE name = ? AND category = ?", SETTINGS[0]
            ).fetchone()[0]
            if found:
                break
            conn.close()
        except sqlite3.OperationalError:
            pass
        if time.time() > deadline:
            print("Config not seeded yet", file=sys.stderr)
            return 1
        time.sleep(2)

    changed = 0
    with conn:
        for name, category in SETTINGS:
            changed += conn.execute(
                "UPDATE Config SET value = 'false', updatedAt = ? "
                "WHERE name = ? AND category = ? AND (value IS NULL OR value != 'false')",
                (int(time.time() * 1000), name, category),
            ).rowcount
    conn.close()
    if changed:
        print("CHANGED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
