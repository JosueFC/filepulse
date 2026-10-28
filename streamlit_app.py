"""Entry point: `streamlit run streamlit_app.py`.

Streamlit Community Cloud is pointed at this file. It lives at the repository
root so the root is on the import path (the app imports `app.core...`) without
needing the package to be installed, and it simply runs the real page,
app/ui/upload.py, on every script run.
"""

import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).parent / "app" / "ui" / "upload.py"), run_name="__main__")
