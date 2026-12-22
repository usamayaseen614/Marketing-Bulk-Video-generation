"""Index mixed-media music libraries and image pools using the transform staging contract."""
from pathlib import Path, PurePosixPath
import shutil
from zipfile import ZipFile

from integrations import drive
from transform_assets import Assets
from social_post_excel import InputError

MUSIC = drive.SOUNDTRACK_SUFFIXES
IMAGES = drive.SOCIAL_IMAGE_SUFFIXES


class SocialAssets(Assets):
    @classmethod
    def zip(cls, file, suffixes):
        paths, indices = [], []
        with ZipFile(file) as archive:
            for idx, entry in enumerate(archive.infolist()):
                path = PurePosixPath(entry.filename.replace("\\", "/"))
                if path.is_absolute() or any(p.startswith(".") or p == "__MACOSX" for p in path.parts):
                    continue
                if not entry.is_dir() and path.suffix.lower() in suffixes:
                    paths.append("/".join(drive.safe_name(p) for p in path.parts))
                    indices.append(idx)
        return cls(archive=file, members=dict(zip(drive.unique_paths(paths), indices)))


def match_file(name, paths):
    exact = [p for p in paths if p.casefold() == name.casefold()]
    matches = exact or [p for p in paths if Path(p).name.casefold() == name.casefold()]
    if len(matches) != 1:
        raise InputError("Select one matching asset for {0} (found {1}).", name, len(matches))
    return matches[0]


def stage(items, pools, dest, defer_drive=False):
    """Snapshot referenced assets. Queued jobs download Drive entries in the worker."""
    selected = {key: set() for key in pools}
    for item in items:
        m = item["meta"]
        if m["post_image"]:
            selected["images"].add(m["post_image"])
        if m["bgm_file"]:
            selected["music"].add(m["bgm_file"])
        for person in m["accounts"].values():
            avatar = person["avatar"]
            if avatar.startswith("pool/"):
                path = dest / avatar
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(person["avatar_path"], path)
            elif avatar:
                selected["avatars"].add(avatar.removeprefix("avatars/"))
    remote = {}
    for group, names in selected.items():
        pool = pools[group]
        if defer_drive and pool.remote:
            remote[group] = {name: pool.remote[name] for name in names}
        else:
            pool.write(dest / group, names)
    return remote
