"""Owner-only, nonblocking locked storage for connector state (Unix flock)."""

import fcntl
import os
import secrets
import stat


class PrivateError(ValueError):
    """Unsafe or unavailable connector storage; messages contain no file contents."""


def _file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1)


class LockedFolder:
    """Hold an exclusive lock. The folder must already exist, with exact mode 0700.

    Use as a context manager. Every operation checks the folder and lock again; state
    files are opened without following links and must be single-link owner files.
    """

    def __init__(self, folder):
        self.path = os.path.abspath(os.fspath(folder))
        self.dirfd = self.lockfd = None

    def __enter__(self):
        try:
            self.dirfd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            self._folder()
            try:
                self.lockfd = os.open('lock', os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                      0o600, dir_fd=self.dirfd)
                os.fchmod(self.lockfd, 0o600)
                os.fsync(self.dirfd)
            except FileExistsError:
                self.lockfd = os.open('lock', os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.dirfd)
            self._lock_file()
            fcntl.flock(self.lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.check()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *args):
        if self.lockfd is not None:
            os.close(self.lockfd)
            self.lockfd = None
        if self.dirfd is not None:
            os.close(self.dirfd)
            self.dirfd = None

    def _folder(self):
        info = os.fstat(self.dirfd)
        path = os.stat(self.path, follow_symlinks=False)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700
                or (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)):
            raise PrivateError('Unsafe connector folder')

    def _lock_file(self):
        info = os.fstat(self.lockfd)
        path = os.stat('lock', dir_fd=self.dirfd, follow_symlinks=False)
        if not _file(info) or (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino):
            raise PrivateError('Unsafe connector lock')

    def check(self):
        self._folder()
        self._lock_file()

    def read(self, name, limit):
        self.check()
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.dirfd)
        try:
            info = os.fstat(fd)
            if not _file(info) or info.st_size > limit:
                raise PrivateError('Unsafe connector state')
            with os.fdopen(fd, 'rb', closefd=False) as source:
                data = source.read(limit + 1)
            if len(data) > limit:
                raise PrivateError('Connector state is too large')
            self.check()
            path = os.stat(name, dir_fd=self.dirfd, follow_symlinks=False)
            if not _file(path) or (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino):
                raise PrivateError('Connector state changed')
            return data
        finally:
            os.close(fd)

    def replace(self, name, data, *, initial=False):
        self.check()
        if not initial:
            # Do not replace a state file that has become unsafe.
            self.read(name, 1024 * 1024)
        elif os.path.lexists(os.path.join(self.path, name)):
            raise PrivateError('Connector state already exists')
        temporary = '.state-' + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=self.dirfd)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb', closefd=False) as target:
                target.write(data)
                target.flush()
                os.fsync(fd)
            self.check()
            if not initial:
                self.read(name, 1024 * 1024)
            else:
                # link is exclusive, so initialization cannot overwrite a file.
                os.link(temporary, name, src_dir_fd=self.dirfd, dst_dir_fd=self.dirfd,
                        follow_symlinks=False)
                os.unlink(temporary, dir_fd=self.dirfd)
                os.fsync(self.dirfd)
                return
            os.replace(temporary, name, src_dir_fd=self.dirfd, dst_dir_fd=self.dirfd)
            os.fsync(self.dirfd)
        finally:
            os.close(fd)
            try:
                os.unlink(temporary, dir_fd=self.dirfd)
            except FileNotFoundError:
                pass
