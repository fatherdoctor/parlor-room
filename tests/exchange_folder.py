"""The folder carrier: two sites on one machine, with a shared folder in place of the shared repository. It has the
methods that the head of `parlor_room/exchange/carrier.py` names, and no secret check, size limit or sign-in."""

import fcntl
import hashlib
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

from parlor_room.config_store import write_atomic
from parlor_room.exchange import records
from parlor_room.exchange.carrier import CarrierError


class FolderCarrier:
    """`branches/parlor-exchange/<pair>/<site ID>` holds a tip. `commits/<tip>` holds a commit whole: its files
    under `tree`, and the tip before it in `parent`. The name of a commit is made from its content."""

    def __init__(self, repository, folder, pair):
        self.shared, self.local = Path(repository), Path(folder)
        self.branches = self.shared / "branches" / (records.BRANCH_PREFIX + pair)

    def hold(self):
        """Nothing to hold: a test runs one carrier for each folder."""

    def fetch(self, site, known):
        with self._locked():                # so the tips are the same before and after the copy
            tips = self._tips(self.branches)
            if tips.get(site) not in known:
                raise CarrierError("habit_broken", "own_branch")
            for tip in tips.values():
                self._copy(tip, self.shared, self.local)
        return tips

    def has(self, tip):
        return self._commit(self.local, tip).is_dir()

    def files(self, tip):
        tree = self._commit(self.local, tip) / "tree"
        if not tree.is_dir():
            raise CarrierError("error", "no_commit")
        return {str(path.relative_to(tree)): path.stat().st_size for path in tree.rglob("*")
                if path.is_file() and not path.is_symlink()}

    def read(self, tip, path):
        return (self._commit(self.local, tip) / "tree" / path).read_bytes()

    def build(self, parent, files):
        files = {**({path: self.read(parent, path) for path in self.files(parent)} if parent else {}), **files}
        name = hashlib.sha256((parent or "").encode("ascii"))
        for path in sorted(files):
            name.update(b"\0%s\0%d\0" % (path.encode("utf-8"), len(files[path])) + files[path])
        tip = name.hexdigest()
        with self._whole(self._commit(self.local, tip)) as made:
            (made / "tree").mkdir()
            for path, data in files.items():
                (made / "tree" / path).parent.mkdir(parents=True, exist_ok=True)
                (made / "tree" / path).write_bytes(data)
            (made / "parent").write_text(parent or "", encoding="ascii")
        return tip

    def push(self, site, tip, expected, force):
        with self._locked():
            now = self._tips(self.branches).get(site)
            if now == tip:
                return
            if now != expected:
                raise CarrierError("habit_broken", "own_branch")
            if self._parent(self.local, tip) != (None if force else expected):
                raise CarrierError("refused", "not_forward")
            self._copy(tip, self.local, self.shared)
            self.branches.mkdir(parents=True, exist_ok=True)
            write_atomic(self.branches / site, tip)
            if force:
                self._forget()
                shutil.rmtree(self.local)

    def _forget(self):
        """Remove the commits that no branch reaches, so what a rewrite dropped is gone from the folder."""
        kept = set()
        for folder in (self.shared / "branches").glob(records.BRANCH_PREFIX + "*"):
            for tip in self._tips(folder).values():
                while tip and tip not in kept:
                    kept.add(tip)
                    tip = self._parent(self.shared, tip)
        for commit in (self.shared / "commits").iterdir():
            if commit.name not in kept:
                shutil.rmtree(commit)

    def remove(self, ended):
        if ended():
            shutil.rmtree(self.local)

    @contextmanager
    def _locked(self):
        if not self.shared.is_dir():
            raise CarrierError("no_remote")
        with open(self.shared / "lock", "ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @staticmethod
    def _tips(folder):
        return {path.name: path.read_text(encoding="ascii") for path in folder.glob("[0-9a-f]*")}

    @staticmethod
    def _commit(root, tip):
        return root / "commits" / tip

    def _parent(self, root, tip):
        return (self._commit(root, tip) / "parent").read_text(encoding="ascii") or None

    def _copy(self, tip, source, target):
        with self._whole(self._commit(target, tip)) as made:
            shutil.copytree(self._commit(source, tip), made, dirs_exist_ok=True, symlinks=True)

    @staticmethod
    @contextmanager
    def _whole(commit):
        """A folder to fill, which becomes `commit` in one rename: a commit is there whole or not at all."""
        commit.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=commit.parent.parent) as made:
            part = Path(made) / "commit"
            part.mkdir()
            yield part
            if not commit.exists():
                part.rename(commit)
