"""Process-wide guard for pypdfium2.

``PdfDocument``/page objects are not thread-safe: concurrent renders in the
same process can corrupt native memory (observed as ``free(): invalid size``
or SIGSEGV). The HTTP server is threaded, and extraction, schedule reading and
drawing previews all touch pdfium, so every in-process call goes through this
one re-entrant lock.
"""

from __future__ import annotations

import threading

PDFIUM_LOCK = threading.RLock()
