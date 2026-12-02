"""Reading vault notes when the vault lives in an iCloud-synced folder.

macOS can move a synced file off the Mac. A background job reading it may then get
EDEADLK ("Resource deadlock avoided") while iCloud fetches it, so wait and try again.
"""
import ctypes
import errno
import sys
import time

RETRY_WAITS = (1, 2, 4, 8, 15)


def allow_icloud_downloads():
    """Background jobs aren't allowed to fetch iCloud-only files by default; allow it for this process."""
    if sys.platform != "darwin":
        return
    IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, IOPOL_SCOPE_PROCESS, IOPOL_MATERIALIZE_DATALESS_FILES_ON = 3, 0, 2
    try:
        ctypes.CDLL(None).setiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, IOPOL_SCOPE_PROCESS,
                                         IOPOL_MATERIALIZE_DATALESS_FILES_ON)
    except (OSError, AttributeError) as e:
        print(f"[vault] couldn't set the iCloud download policy: {e}", file=sys.stderr)


allow_icloud_downloads()


def read_note(path, **kwargs):
    for wait in RETRY_WAITS:
        try:
            return path.read_text(**kwargs)
        except OSError as e:
            if e.errno != errno.EDEADLK:
                raise
            print(f"[vault] {path.name} is being fetched from iCloud, retrying in {wait}s", file=sys.stderr)
            time.sleep(wait)
    return path.read_text(**kwargs)
