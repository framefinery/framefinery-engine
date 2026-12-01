"""Reviewer-owned screenshot roster, checked before and after acquisition."""

from hashlib import file_digest
import os
from pathlib import Path
import stat

import generate_test_vectors as vectors
import release_score as score


GENERATED_PATTERNS = frozenset({"black", "checker", "gradient", "color_blocks", "bitdepth_canary"})


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fingerprint(path):
    before = path.stat()
    require(stat.S_ISREG(before.st_mode), f"screenshot input is not a regular file: {path}")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        require(stat.S_ISREG(opened.st_mode), f"screenshot input changed type: {path}")
        digest = file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
    def identity(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    require(identity(before) == identity(opened) == identity(after) == identity(path.stat()), f"screenshot input changed while reading: {path}")
    return {"bytes": before.st_size, "sha256": digest}


def verify(roster, set_dir, required_names, candidate, protect):
    score.object_fields(roster, "screenshot roster", ("version", "sets"))
    require(type(roster["version"]) is int and roster["version"] == 1, "unknown screenshot roster version")
    score.object_fields(roster["sets"], "screenshot roster.sets", required_names)
    protect(set_dir)
    local = set_dir / vectors.LOCAL_SET_DIR
    if local.exists() or local.is_symlink():
        protect(local)
    effective = {path.stem: path for path in vectors.manifest_paths(set_dir) if path.stem in required_names}
    result = {}
    for name in required_names:
        entry = roster["sets"][name]
        score.object_fields(entry, f"screenshot {name}", ("manifest", "sources"))
        manifest = entry["manifest"]
        score.object_fields(manifest, f"screenshot {name}.manifest", ("path", "bytes", "sha256"))
        allowed = {f"{name}.csv", f"{vectors.LOCAL_SET_DIR}/{name}.csv"}
        require(manifest["path"] in allowed, f"invalid effective screenshot manifest path: {name}")
        path = effective.get(name)
        require(path == set_dir / manifest["path"], f"effective screenshot manifest differs: {name}")
        protect(path)
        score.number(manifest["bytes"], f"screenshot {name}.manifest.bytes", integer=True)
        score.digest_field(manifest["sha256"], f"screenshot {name}.manifest.sha256")
        require(fingerprint(path)=={k:manifest[k] for k in ("bytes","sha256")},
                f"screenshot manifest bytes differ: {name}")
        sources = entry["sources"]
        require(isinstance(sources, dict), f"screenshot {name}.sources must be an object")
        for declared,pin in sources.items():
            score.object_fields(pin, f"screenshot source {declared}", ("path","bytes","sha256"))
            score.string(declared, "screenshot declared source")
            score.string(pin["path"], "screenshot resolved source path")
            score.number(pin["bytes"], "screenshot source size", integer=True)
            score.digest_field(pin["sha256"], "screenshot source digest")
            source = Path(pin["path"])
            require(source.is_absolute(), f"screenshot source must be absolute: {source}")
            protect(source)
            require(fingerprint(source)=={k:pin[k] for k in ("bytes","sha256")},
                    f"screenshot source bytes differ: {declared}")
        parsed = vectors.load_vector_set(path, repo_root=candidate)
        used = {}
        for vector in parsed.vectors:
            vectors.validate_vector(vector)
            if vector.pattern in {"source_crop","source_crop_canary"}:
                require(vector.source in parsed.sources, f"undeclared screenshot crop source: {vector.name}")
                source = parsed.sources[vector.source]
                require(vector.frames == 1 and vector.crop_x is not None and vector.crop_y is not None
                        and vector.crop_x + vector.width <= source.width
                        and vector.crop_y + vector.height <= source.height,
                        f"invalid screenshot crop dimensions: {vector.name}")
                declared = source.path
                # The crop generator opens this path directly in the worker's checkout.
                resolved = protect(candidate / declared)
            elif vector.pattern in {"source_file","source_y4m_convert"}:
                require(vector.source_path is not None, f"undeclared screenshot source: {vector.name}")
                declared = vector.source_path
                expanded = vectors.resolve_manifest_path(declared, vector.name, repo_root=candidate)
                # Preserve the declared lexical relative path for ancestor checks when no variables are used.
                if not declared.is_absolute() and not vectors.MANIFEST_ENV_RE.search(str(declared)):
                    expanded = candidate / declared
                resolved = protect(expanded)
            else:
                require(vector.pattern in GENERATED_PATTERNS and vector.source is None
                        and vector.source_path is None, f"unsupported screenshot recipe: {vector.name}")
                continue
            used[str(declared)] = str(resolved)
        require(used == {declared:pin["path"] for declared,pin in sources.items()},
                f"screenshot source roster differs: {name}")
        result[name]={"manifest":manifest, "sources":sources}
    return result
