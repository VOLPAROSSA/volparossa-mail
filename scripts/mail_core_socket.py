# SPDX-License-Identifier: GPL-3.0-only

import grp
import os
from pathlib import Path
import pwd
import stat


def packaged_control_socket(path: Path, info: os.stat_result) -> bool:
    if stat.S_IMODE(info.st_mode) != 0o660:
        return False
    try:
        agent = pwd.getpwnam("volparossa").pw_uid
        operators = grp.getgrnam("volparossa-users").gr_gid
    except KeyError:
        return False
    if info.st_uid != agent or info.st_gid != operators or operators not in {os.getegid(), *os.getgroups()}:
        return False
    for ancestor in reversed(path.parent.parents):
        directory = ancestor.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid not in (0, agent)
                or directory.st_mode & 0o022):
            return False
    parent = path.parent.lstat()
    return (stat.S_ISDIR(parent.st_mode) and parent.st_uid == agent and parent.st_gid == operators
            and stat.S_IMODE(parent.st_mode) == 0o750)


def uses_packaged_control_socket(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISSOCK(info.st_mode):
        if info.st_uid == os.getuid() and not info.st_mode & 0o077:
            return False
        if packaged_control_socket(path, info):
            return True
    raise ValueError("unsafe selected Core control socket")
