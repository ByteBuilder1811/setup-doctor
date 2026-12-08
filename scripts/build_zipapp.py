"""Build a dependency-free CLI archive with Python's standard library."""
from pathlib import Path
from tempfile import TemporaryDirectory
import zipapp
import shutil

root = Path(__file__).resolve().parents[1]
out = root / "dist" / "setup-doctor.pyz"
out.parent.mkdir(exist_ok=True)
with TemporaryDirectory() as tmp:
    stage = Path(tmp)
    shutil.copytree(root / "setup_doctor", stage / "setup_doctor",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (stage / "__main__.py").write_text("from setup_doctor.__main__ import main\nraise SystemExit(main())\n", encoding="utf-8")
    zipapp.create_archive(stage, out, compressed=True)
print(out.relative_to(root))
