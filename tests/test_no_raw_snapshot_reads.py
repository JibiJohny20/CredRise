import pathlib, re

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_snapshot_data_is_never_read_with_plain_json_loads():
    bad = []
    for f in [ROOT / "app.py", *(ROOT / "core").glob("*.py")]:
        for n, line in enumerate(f.read_text(encoding="utf8").splitlines(), 1):
            if re.search(r"json\.loads\((s|r|snap|row)\[.data.\]", line):
                bad.append(f"{f.name}:{n}")
    assert not bad, "Use db.unseal() for snapshots: " + ", ".join(bad)
