#!/usr/bin/env python3
"""Verify recipes on a Debian runner and apply verified catalogue updates."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import tomllib

import tomli_w


def command(*args, cwd=None, stderr=None):
    return subprocess.check_output(args, cwd=cwd, stderr=stderr, text=True)


def revision(directory):
    return command("git", "rev-parse", "HEAD", cwd=directory).strip()


def toml(path):
    if path.exists():
        return tomllib.loads(path.read_text())
    return {}


def recipe_paths(root):
    return {path.relative_to(root).as_posix() for path in (root / "packages").rglob("*.debscript")
            if path.is_file() and not path.is_symlink()}


def sibling(path, suffix):
    return str(PurePosixPath(path).with_suffix(suffix))


def unit(path):
    parts = PurePosixPath(path).parts
    if (len(parts) < 3 or parts[0] != "packages" or ".." in parts or
            not re.fullmatch(r"[a-z0-9][a-z0-9.+-]*", parts[1]) or
            not path.endswith(".debscript")):
        raise ValueError(f"Invalid recipe path {path!r}")
    return parts[1]


def dependencies(root, path, metadata):
    directory = (root / path).parent
    dependencies = set()
    for reference in metadata.get("extramakedepends", []) + metadata.get("extradepends", []):
        filename = reference.partition(":")[0]
        dependency = (directory / filename).resolve().relative_to(root).as_posix()
        unit(dependency)
        dependencies.add(dependency)
    return dependencies


def order(paths, graph):
    completed = set()
    active = set()

    def visit(path):
        if path in active:
            raise ValueError(f"Cycle de dépendances autour de {path}")
        if path in completed:
            return
        active.add(path)
        for dependency in sorted(graph[path]):
            if dependency not in paths:
                raise ValueError(f"Dépendance absente pour {path}: {dependency}")
            yield from visit(dependency)
        active.remove(path)
        completed.add(path)
        yield path

    for path in sorted(paths):
        yield from visit(path)


def connected_units(graph, old_graph):
    links = defaultdict(set)
    for dependency_graph in (graph, old_graph):
        for path, refs in dependency_graph.items():
            package = unit(path)
            links[package]
            for ref in refs:
                other = unit(ref)
                links[package].add(other)
                links[other].add(package)
    remaining = set(links)
    while remaining:
        component = set()
        queue = [min(remaining)]
        while queue:
            package = queue.pop()
            if package in remaining:
                remaining.remove(package)
                component.add(package)
                queue.extend(links[package])
        yield component


def suite_names():
    suites = set()
    for alias in ("stable", "testing"):
        release = command("curl", "--fail", "--silent", "--show-error", "--location",
                          "--proto", "=https", "--proto-redir", "=https",
                          f"https://deb.debian.org/debian/dists/{alias}/Release")
        match = re.search(r"^Codename:\s*([a-z][a-z0-9-]*)\s*$", release, re.MULTILINE)
        if not match:
            raise ValueError(f"Codename Debian introuvable pour {alias}")
        suites.add(match[1])
    return suites


def verified(lock):
    return {(entry["suite"], entry["arch"]) for entry in lock.get("verified", [])}


def resolution_fields(node, arch):
    result = {}
    for key in ("pkgver", "source", "sha256", "commit", "ref"):
        value = node.get(key)
        if isinstance(value, dict):
            value = value.get(arch, value.get("all"))
        if value is not None:
            result[key] = value
    for key in ("package", "sources", "git_sources"):
        children = {name: resolution_fields(data, arch)
                    for name, data in node.get(key, {}).items()}
        children = {name: data for name, data in children.items() if data}
        if children:
            result[key] = children
    return result


def same_resolution(candidate, previous, suite, arch):
    return (
        candidate.get("recipe_sha256") == previous.get("recipe_sha256")
        and compare_resolution(candidate, suite, arch) == compare_resolution(previous, suite, arch)
    )


def compare_resolution(lock, suite, arch):
    shared = resolution_fields(lock, arch)
    scoped = resolution_fields(lock.get("target", {}).get(suite, {}), arch)
    # Generated resolutions carry the version per target, including per package
    # for split builds. The representative header version can describe another target.
    if "pkgver" in scoped or any("pkgver" in package for package in scoped.get("package", {}).values()):
        shared.pop("pkgver", None)
    return shared, scoped


def public_packages(paths, pkgname):
    packages = []
    for path in paths.splitlines():
        fields = {}
        for line in command("dpkg-deb", "-f", path, "Package", "Version", "Architecture",
                            "Makedebpkg-Recipe").splitlines():
            key, _, value = line.partition(":")
            fields[key] = value.strip()
        if fields.get("Makedebpkg-Recipe") != pkgname:
            continue
        name = fields["Package"]
        if not name.endswith("-dbgsym"):
            packages.append({"name": name, "pkgver": fields["Version"], "arch": fields["Architecture"]})
    if not packages:
        raise ValueError(f"Aucune sortie binaire vérifiée pour {pkgname}")
    return packages


def previous_packages(entry, suite, arch):
    return [
        {"name": pkg["name"], "pkgver": pkg["pkgver"], "arch": binary_arch}
        for pkg in entry.get("packages", [])
        for target in pkg.get("targets", [])
        if (target["suite"], target["arch"]) == (suite, arch)
        for binary_arch in [target["binary_arch"]]
    ]


def index_entry(path, info, lock, graph, metadata, outputs):
    entry = {
        "pkgname": info["pkgname"], "path": path, "pkgver": lock["pkgver"],
        "arch": info.get("arch", []), "license": info.get("license", []),
        "verified": lock["verified"],
    }
    for source, field in (("type", "type"), ("from", "from"), ("pkgdesc", "pkgdesc"),
                          ("url", "homepage"), ("target", "target")):
        if info.get(source) is not None:
            entry[field] = info[source]
    repos = {metadata[dep]["pkgname"] for dep in graph[path] if metadata[dep].get("type") == "repository"}
    entry["required_repositories"] = sorted(repos)
    entry["local_prerequisites"] = sorted(metadata[dep]["pkgname"] for dep in graph[path]
                                          if metadata[dep].get("type") != "repository")
    optional = {name: group for group, names in info.get("optional_groups", {}).items() for name in names}
    binaries = {}
    for suite, arch in sorted(verified(lock)):
        for binary in outputs.get((path, suite, arch), []):
            key = binary["name"], binary["pkgver"]
            package = binaries.setdefault(key, {"name": key[0], "pkgver": key[1],
                                                "arch": set(), "targets": []})
            if key[0] in optional:
                package["optional_group"] = optional[key[0]]
            package["arch"].add(binary["arch"])
            package["targets"].append({"suite": suite, "arch": arch, "binary_arch": binary["arch"]})
    entry["packages"] = [{**binaries[key], "arch": sorted(binaries[key]["arch"])} for key in sorted(binaries)]
    return entry


def write_summary(rows, held):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    with open(path, "a") as summary:
        summary.write("## Vérification du catalogue\n\n")
        if held:
            summary.write("Versions précédentes conservées pour " + ", ".join(sorted(held)) + ".\n\n")
        summary.write("| Recette | Suite | Architecture | Résultat |\n| --- | --- | --- | --- |\n")
        for path, suite, arch, status in rows:
            summary.write(f"| `{path}` | {suite} | {arch} | {status} |\n")
        if any("échec" in status for _, _, _, status in rows):
            summary.write("\nTélécharger l’artefact `catalogue-logs` pour consulter les journaux par cible.\n")


def build(source, published, results, engine, cache):
    results.mkdir(parents=True, exist_ok=True)
    logs = results / "logs"
    logs.mkdir(exist_ok=True)
    paths = recipe_paths(source)
    old_paths = recipe_paths(published)
    old_index = {entry["path"]: entry for entry in toml(published / "index.toml").get("recipes", [])}
    metadata = {path: json.loads(command(engine, "--metadata", path, cwd=source)) for path in sorted(paths)}
    graph = {path: dependencies(source, path, info) for path, info in metadata.items()}
    old_graph = {path: dependencies(published, path, toml(published / path)) for path in old_paths}
    ordered = list(order(paths, graph))
    old_locks = {path: toml(published / sibling(path, ".lock")) for path in paths | old_paths}
    requested = defaultdict(set)
    suites = suite_names()
    for path, info in metadata.items():
        declared_suites = {info["target"]} if info.get("target") not in (None, "all") else suites
        if info.get("repository") and info["repository"].get("targets"):
            declared_suites &= set(info["repository"]["targets"])
        arches = info.get("arch", [])
        for suite in declared_suites:
            if not arches or set(arches) & {"amd64", "all", "any"}:
                requested[suite, "amd64"].add(path)
            if "i386" in arches:
                requested[suite, "i386"].add(path)
        for target in verified(old_locks[path]):
            if target[1] in ("amd64", "i386"):
                requested[target].add(path)

    outputs = {}
    for path in ordered:
        old_lock = old_locks[path]
        fingerprint = command(engine, "--recipe-sha256", path, cwd=source).strip()
        if old_lock.get("recipe_sha256") == fingerprint:
            shutil.copyfile(published / sibling(path, ".lock"), source / sibling(path, ".lock"))
            for suite, arch in verified(old_lock):
                outputs[path, suite, arch] = previous_packages(old_index.get(path, {}), suite, arch)

    failed = defaultdict(set)
    rows = []
    for (suite, arch), roots in sorted(requested.items()):
        selected = set(roots)
        for path in reversed(ordered):
            if path in selected:
                selected.update(graph[path])
        resolved = {}
        target_dirty = set()
        options = ["--suite", suite, "--arch", arch, "--cache-dir", str(cache)]
        with tempfile.TemporaryDirectory(prefix="catalogue-") as directory:
            workspace = Path(directory)
            for path in ordered:
                if path not in selected:
                    continue
                log = logs / suite / arch / sibling(path, ".log")
                log.parent.mkdir(parents=True, exist_ok=True)
                sidecar = source / sibling(path, ".lock")
                previous = toml(sidecar)
                try:
                    with log.open("w") as stream:
                        print(f"Resolve {path} ({suite}/{arch})", flush=True)
                        resolution = command(engine, "--resolve", *options, path, cwd=source, stderr=stream)
                        resolved[path] = resolution
                        candidate = tomllib.loads(resolution)
                        if ((suite, arch) not in verified(previous) or not outputs.get((path, suite, arch))
                                or not same_resolution(candidate, previous, suite, arch)
                                or graph[path] & target_dirty or any((suite, arch) in failed[dep] for dep in graph[path])):
                            target_dirty.add(path)
                except (subprocess.CalledProcessError, ValueError) as error:
                    failed[path].add((suite, arch))
                    rows.append((path, suite, arch, "échec de résolution"))
                    print(f"{path}: {error}", flush=True)

            for path in ordered:
                if path not in resolved:
                    continue
                if any((suite, arch) in failed[dep] for dep in graph[path]):
                    failed[path].add((suite, arch))
                    rows.append((path, suite, arch, "échec d’un prérequis"))
                    continue
                if path not in target_dirty:
                    rows.append((path, suite, arch, "à jour"))
                    continue
                print(f"Build {path} ({suite}/{arch})", flush=True)
                log = logs / suite / arch / sibling(path, ".log")
                sidecar = source / sibling(path, ".lock")
                before = sidecar.read_bytes() if sidecar.exists() else None
                try:
                    with tempfile.TemporaryDirectory(dir=workspace) as build_dir, log.open("a") as stream:
                        stage = Path(build_dir)
                        file = stage / "resolution.toml"
                        file.write_text(resolved[path])
                        artifacts = command(engine, "--lock", "--resolution", file, *options,
                                            "--output-dir", stage / "packages", path, cwd=source, stderr=stream)
                        outputs[path, suite, arch] = public_packages(artifacts, metadata[path]["pkgname"])
                        command(engine, "--validate", path, cwd=source, stderr=stream)
                        if (suite, arch) not in verified(toml(sidecar)):
                            raise ValueError("Le moteur n’a pas enregistré la cible vérifiée")
                    rows.append((path, suite, arch, "build validé"))
                except (subprocess.CalledProcessError, ValueError, KeyError) as error:
                    if before is None:
                        sidecar.unlink(missing_ok=True)
                    else:
                        sidecar.write_bytes(before)
                    failed[path].add((suite, arch))
                    rows.append((path, suite, arch, "échec de build"))
                    print(f"{path}: {error}", flush=True)

    locks = {path: toml(source / sibling(path, ".lock")) for path in paths}
    accepted = set()
    held = set()
    for component in connected_units(graph, old_graph):
        members = {path for path in paths if unit(path) in component}
        if all(verified(locks[path]) and verified(old_locks[path]) <= verified(locks[path])
               and not verified(old_locks[path]) & failed[path] for path in members):
            accepted.update(component)
        else:
            held.update(component)
    entries = {path: entry for path, entry in old_index.items() if unit(path) not in accepted}
    new_locks = {}
    for path in sorted(paths):
        if unit(path) in accepted:
            entries[path] = index_entry(path, metadata[path], locks[path], graph, metadata, outputs)
            new_locks[path] = (source / sibling(path, ".lock")).read_text()
    write_summary(rows, held)
    (results / "result.json").write_text(json.dumps({
        "source": revision(source), "published": revision(published), "units": sorted(accepted),
        "locks": new_locks, "recipes": [entries[path] for path in sorted(entries)],
    }, ensure_ascii=False))


def publish(source, published, result, source_sha, published_sha):
    data = json.loads(result.read_text())
    if (revision(source), revision(published), data["source"], data["published"]) != (
            source_sha, published_sha, source_sha, published_sha):
        raise ValueError("Le snapshot des branches a changé depuis la vérification")

    paths = recipe_paths(source)
    old_paths = recipe_paths(published)
    units = set(data["units"])
    if not units <= {unit(path) for path in paths | old_paths}:
        raise ValueError("Un dossier à publier est absent des deux commits Git")
    expected = {path for path in paths if unit(path) in units}
    locks = data["locks"]
    if set(locks) != expected:
        raise ValueError("Il manque un verrou vérifié dans un dossier à publier")
    for path in expected:
        sidecar = source / sibling(path, ".lock")
        if sidecar.exists() or sidecar.is_symlink():
            raise ValueError(f"Un verrou généré est présent dans develop: {sidecar}")

    entries = {}
    for entry in data["recipes"]:
        path = entry["path"]
        if path in entries:
            raise ValueError(f"Entrée dupliquée: {path}")
        if path in expected:
            lock = tomllib.loads(locks[path])
            recipe = toml(source / path)
        elif path in old_paths and unit(path) not in units:
            lock = toml(published / sibling(path, ".lock"))
            recipe = toml(published / path)
        else:
            raise ValueError(f"Recette hors du catalogue publié: {path}")
        if (lock.get("schema") != 1 or not verified(lock) or
                lock.get("verified") != entry["verified"] or lock.get("pkgver") != entry["pkgver"] or
                not re.fullmatch(r"[a-fA-F0-9]{64}", lock.get("recipe_sha256", "")) or
                recipe["pkgname"] != entry["pkgname"]):
            raise ValueError(f"Index et verrou incompatibles pour {path}")
        entries[path] = entry
    if not expected <= entries.keys():
        raise ValueError("Il manque une entrée pour une recette à publier")

    for name in sorted(units):
        relative = Path("packages") / name
        directory = published / relative
        if directory.is_symlink():
            raise ValueError(f"Dossier de recette symbolique: {relative}")
        if directory.exists():
            shutil.rmtree(directory)
        if (source / relative).is_dir():
            shutil.copytree(source / relative, directory, symlinks=True)
        for path in sorted(expected):
            if unit(path) == name:
                (published / sibling(path, ".lock")).write_text(locks[path])
        command("git", "add", "-A", "--", relative, cwd=published)

    index = published / "index.toml"
    old = toml(index)
    rows = [entries[path] for path in sorted(entries)]
    if (old or rows) and (old.get("schema"), old.get("recipes")) != (1, rows):
        new = {"schema": 1, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "recipes": rows}
        text = tomli_w.dumps(new)
        if tomllib.loads(text) != new:
            raise ValueError("Le nouvel index TOML ne se relit pas à l’identique")
        index.write_text(text)
        command("git", "add", "--", "index.toml", cwd=published)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    builder = modes.add_parser("build")
    for name in ("source", "published", "results", "engine", "cache"):
        builder.add_argument(name, type=lambda value: Path(value).resolve())
    publisher = modes.add_parser("publish")
    for name in ("source", "published", "result"):
        publisher.add_argument(name, type=lambda value: Path(value).resolve())
    publisher.add_argument("source_sha")
    publisher.add_argument("published_sha")
    options = vars(parser.parse_args())
    mode = options.pop("mode")
    (build if mode == "build" else publish)(**options)


if __name__ == "__main__":
    main()
