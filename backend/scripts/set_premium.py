"""Switch premium (seat-release alerts) on or off for an account.

    python scripts/set_premium.py someone@example.com on
    python scripts/set_premium.py someone@example.com off
    python scripts/set_premium.py --list

Uses DATABASE_URL from .env, like the app.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlmodel import Session, select  # noqa: E402

from app import db  # noqa: E402
from app.models import User  # noqa: E402


def main(argv: list[str]) -> int:
    with Session(db.engine) as s:
        if argv[:1] == ["--list"]:
            for u in s.exec(select(User).where(User.premium == True)).all():  # noqa: E712
                print(u.email)
            return 0
        if len(argv) != 2 or argv[1] not in ("on", "off"):
            print(__doc__)
            return 2
        u = s.exec(select(User).where(User.email == argv[0].strip().lower())).first()
        if u is None:
            print(f"No account uses {argv[0]}.")
            return 1
        u.premium = argv[1] == "on"
        s.add(u)
        s.commit()
        print(f"Premium is now {'ON' if u.premium else 'OFF'} for {u.email}.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
