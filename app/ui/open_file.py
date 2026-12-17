"""Show a label or PDF the app produced, inside the app.

Product rule: shipping documents never open a browser. Mac App Store Guideline 4
and the sandbox already forbade Safari; the same in-app viewer is now used on
every channel (direct download, Microsoft Store, MAS).

EasyPost account signup, Paddle checkout, store listings and a GitHub star still
leave the app: those are other sites, not files this app created.
"""

from typing import Optional

from app.ui.widgets.document_dialog import show_document


def open_label(url_or_path: str, file_type: Optional[str] = None, *args, **kwargs) -> None:
    """Preview *url_or_path* in an in-app dialog, with Save.

    Extra positional args are ignored so a QPushButton.clicked ``checked`` flag
    passed through ``functools.partial`` cannot be mistaken for a MIME type.
    """
    if isinstance(file_type, bool):
        file_type = None
    show_document(url_or_path, file_type=file_type)
