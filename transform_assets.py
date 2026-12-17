"""Index uploads without extracting them; materialize only requested assets."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
import shutil
from typing import BinaryIO, Iterable
from zipfile import ZipFile

from integrations import drive
from workspace import is_video


@dataclass
class Assets:
    uploads: dict[str, BinaryIO] = field(default_factory=dict)
    remote: dict[str, dict] = field(default_factory=dict)
    archive: BinaryIO | None = None
    members: dict[str, int] = field(default_factory=dict)

    @property
    def paths(self) -> list[str]:
        return [*self.uploads, *self.remote, *self.members]

    @classmethod
    def files(cls, uploads: Iterable) -> Assets:
        files = list(uploads)
        names = drive.unique_names(drive.safe_name(Path(f.name).name) for f in files)
        return cls(uploads=dict(zip(names, files)))

    @classmethod
    def zip(cls, file: BinaryIO) -> Assets:
        members, paths = [], []
        with ZipFile(file) as zf:
            for i, member in enumerate(zf.infolist()):
                path = PurePosixPath(member.filename.replace("\\", "/"))
                if member.is_dir() or not is_video(path) or any(p.startswith(".") or p == "__MACOSX"
                                                               for p in path.parts):
                    continue
                if path.is_absolute():
                    raise ValueError("Expected a relative ZIP path.")
                paths.append("/".join(map(drive.safe_name, path.parts)))
                members.append(i)
        return cls(archive=file, members=dict(zip(drive.unique_paths(paths), members)))

    @classmethod
    def folder(cls, link: str, kind: str) -> Assets:
        files = drive.list_videos(drive.extract_id(link), kind=kind, with_paths=True, max_depth=None)
        return cls(remote={f["path"]: f for f in files})

    def write(self, dest: Path, names: Iterable[str]) -> None:
        """Write selected local or remote assets. Used by staging and previews."""
        if self.archive is not None:
            with ZipFile(self.archive) as archive:
                members = archive.infolist()
                for name in names:
                    path = dest / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(members[self.members[name]]) as src, path.open("wb") as out:
                        shutil.copyfileobj(src, out)
            return
        for name in names:
            path = dest / name
            if name in self.remote:
                entry = self.remote[name]
                drive.download_file(entry["id"], path, entry["size"])
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                source = self.uploads[name]
                source.seek(0)
                with path.open("wb") as out:
                    shutil.copyfileobj(source, out)
