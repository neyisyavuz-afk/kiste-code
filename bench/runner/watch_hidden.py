#!/usr/bin/env python3
"""Watch bench/hidden recursively and log opens/accesses; stops when a stop file appears."""
import ctypes
import json
import os
import select
import struct
import sys
import time
from pathlib import Path

IN_ACCESS = 0x00000001
IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_CLOSE_WRITE = 0x00000008
IN_CLOSE_NOWRITE = 0x00000010
IN_OPEN = 0x00000020
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_Q_OVERFLOW = 0x00004000
MASK = IN_ACCESS | IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE | IN_CLOSE_NOWRITE | IN_OPEN | IN_CREATE | IN_DELETE


def add_tree(libc, fd, root):
    dirs = [root]
    while dirs:
        cur = dirs.pop()
        wd = libc.inotify_add_watch(fd, os.fsencode(cur), MASK)
        if wd < 0:
            raise OSError(ctypes.get_errno(), f'inotify_add_watch: {cur}')
        yield wd, cur
        with os.scandir(cur) as entries:
            dirs.extend(entry.path for entry in entries if entry.is_dir(follow_symlinks=False))


def main():
    root = Path(sys.argv[1]).resolve()
    log = Path(sys.argv[2])
    stop = Path(sys.argv[3])
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK)
    if fd < 0:
        raise SystemExit(f'inotify_init1 failed: {os.strerror(ctypes.get_errno())}')
    watches = dict(add_tree(libc, fd, root))
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w', encoding='utf-8') as out:
        out.write(json.dumps({'event': 'started', 't': time.time(), 'root': str(root)}) + '\n')
        out.flush()
        while True:
            stopping = stop.exists()
            try:
                ready, _, _ = select.select([fd], [], [], 0 if stopping else 0.25)
            except InterruptedError:
                continue
            if not ready:
                if stopping:
                    break
                continue
            try:
                data = os.read(fd, 1 << 20)
            except BlockingIOError:
                continue
            off = 0
            while off + 16 <= len(data):
                wd, mask, cookie, length = struct.unpack_from('iIII', data, off)
                off += 16
                if mask & IN_Q_OVERFLOW:
                    raise RuntimeError('Inotify-Ereignisse verloren')
                name = data[off:off + length].split(b'\0', 1)[0].decode('utf-8', 'replace')
                off += length
                base = watches.get(wd, '')
                path = os.path.join(base, name) if name else base
                if os.path.isdir(path):
                    continue
                out.write(json.dumps({'event': 'file', 't': time.time(), 'path': path,
                                      'mask': mask}, ensure_ascii=False) + '\n')
                out.flush()
    os.close(fd)


if __name__ == '__main__':
    main()
