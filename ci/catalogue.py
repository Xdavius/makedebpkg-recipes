#!/usr/bin/env python3
"""Verify recipes on a Debian runner and apply verified catalogue updates."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import tomllib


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


def changed_files(source, before):
    if not before or re.fullmatch(r"0{40}", before):
        return None
    if not re.fullmatch(r"[a-f0-9]{40}", before):
        raise ValueError(f"Commit de départ invalide: {before!r}")
    try:
        command("git", "cat-file", "-e", f"{before}^{{commit}}", cwd=source, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        print(f"Commit de départ {before} indisponible, contrôle complet du catalogue", flush=True)
        return None
    changes = command("git", "diff", "--name-only", "--no-renames", "-z", before, "HEAD",
                      "--", "packages/", cwd=source)
    return set(filter(None, changes.split("\0")))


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


def dependency_signature(lock, suite, arch):
    if (suite, arch) not in verified(lock):
        return None
    data = [lock["recipe_sha256"], compare_resolution(lock, suite, arch)]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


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


def recipe_files(root, path, recipe):
    """List publishable inputs of a recipe, excluding other Debscripts."""
    folder = (root / path).parent
    files = set(recipe.get("patches", []))
    sections = [recipe, *(item for item in recipe.get("package", {}).values()
                          if isinstance(item, dict))]
    for section in sections:
        files.update(item.partition(":")[0] for item in section.get("local_files", []))
        files.update(file for file in section.get("scripts", {}).values() if isinstance(file, str))
        kind = section.get("type", recipe.get("type"))
        if kind in {"deb", "binary", "appimage"}:
            values = [section.get("source"), *(item.get("source") for item in section.get("sources", {}).values())]
            for value in values:
                for location in value.values() if isinstance(value, dict) else [value]:
                    if isinstance(location, str) and location and "://" not in location:
                        files.add(location)
    repository = recipe.get("repository", {})
    for section in [repository, *repository.get("variants", {}).values()]:
        if section.get("key"):
            files.add(section["key"])
    descriptor = recipe.get("source", "")
    if isinstance(descriptor, str) and descriptor.endswith(".dsc") and "://" not in descriptor:
        files.add(descriptor)
        if (folder / descriptor).is_file():
            text = (folder / descriptor).read_text()
            match = re.search(r"^Checksums-Sha256:\s*\n((?:[ \t].*\n)+)", text, re.MULTILINE)
            if match:
                for line in match[1].splitlines():
                    fields = line.split()
                    if len(fields) == 3:
                        component = Path(descriptor).parent / fields[2]
                        if (folder / component).is_file():
                            files.add(str(component))
    result = {path}
    for file in files:
        resolved = (folder / file).resolve()
        resolved.relative_to(folder)
        relative = resolved.relative_to(root).as_posix()
        if relative.endswith((".debscript", ".lock")):
            raise ValueError(f"Entrée locale réservée pour {path}: {relative}")
        result.add(relative)
        declared = (folder / file).absolute()
        if declared.is_symlink():
            result.add(declared.relative_to(root).as_posix())
    return result


def catalogue_paths(root):
    recipes, graph, files, errors = {}, {}, {}, {}
    for path in recipe_paths(root):
        recipes[path], graph[path], files[path] = {}, set(), {path}
        try:
            recipe = toml(root / path)
            graph[path] = dependencies(root, path, recipe)
            files[path] = recipe_files(root, path, recipe)
            recipes[path] = recipe
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            errors[path] = str(error)
    return recipes, graph, files, errors


def plan(source, published, output, changed_since=None, iteration=1, batch_size=32):
    recipes, graph, files, _ = catalogue_paths(source)
    old_recipes, old_graph, old_files, _ = catalogue_paths(published)
    changes = changed_files(source, changed_since)
    if changes is None:
        selected = set(recipes) | set(old_recipes)
    else:
        selected = {path for inventory in (old_files, files)
                    for path, inputs in inventory.items() if inputs & changes}
        # A pushed prerequisite also invalidates its consumers.
        while True:
            affected = {path for edges in (graph, old_graph) for path, deps in edges.items()
                        if deps & selected}
            if affected <= selected:
                break
            selected.update(affected)
        # Some of the dependencies may not yet be published. Include only
        # those that are absent or have unpublished local changes.
        pending = list(selected & recipes.keys())
        while pending:
            path = pending.pop()
            for dep in graph[path]:
                if dep not in selected and dep in recipes and (
                        not (published / sibling(dep, ".lock")).is_file()
                        or any(file_identity(source / file) != file_identity(published / file)
                               for file in files[dep])):
                    selected.add(dep)
                    pending.append(dep)
    candidates = sorted(selected & recipes.keys())
    size = min(max(batch_size, 1), 256)
    pages = max(1, (len(candidates) + size - 1) // size)
    slot = (iteration - 1) % pages if changes is None else 0
    chosen = candidates[slot * size:(slot + 1) * size]
    data = {"source": revision(source), "published": revision(published),
            "recipes": chosen, "removed": sorted(selected - recipes.keys()),
            "deferred": len(candidates) - len(chosen)}
    output.write_text(json.dumps(data, ensure_ascii=False))
    print(f"{len(chosen)} recettes à vérifier, {data['deferred']} hors de ce passage", flush=True)


def targets(info, old_lock, aliases):
    target = info.get("target")
    suites = {target} if target not in (None, "all") else set(aliases)
    repository = info.get("repository")
    if repository and repository.get("targets"):
        suites &= set(repository["targets"])
    arches = set(info.get("arch", []))
    requested = set()
    for suite in suites:
        if not arches or arches & {"amd64", "all", "any"}:
            requested.add((suite, "amd64"))
        if "i386" in arches:
            requested.add((suite, "i386"))
    requested.update((suite, arch) for suite, arch in verified(old_lock) if arch in {"amd64", "i386"})
    return sorted(requested)


def build_recipe(source, published, results, engine, cache, recipe):
    results.mkdir(parents=True, exist_ok=True)
    record = {"path": recipe, "source": revision(source), "published": revision(published),
              "errors": []}
    try:
        verify_recipe(source, published, results, engine, cache, recipe, record)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        record["errors"].append({"stage": "préparation", "message": str(error)})
    (results / "result.json").write_text(json.dumps(record, ensure_ascii=False))
    for error in record["errors"]:
        target = f" ({error['suite']}/{error['arch']})" if "suite" in error else ""
        warning = f"{recipe}{target} : échec de {error['stage']}. Voir les journaux de la recette."
        print("::warning::" + warning.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A"))


def verify_recipe(source, published, results, engine, cache, recipe, record):
    paths = recipe_paths(source)
    if recipe not in paths:
        raise ValueError(f"Recette absente : {recipe}")
    raw, graph, _, parse_errors = catalogue_paths(source)
    selected = {recipe}
    pending = [recipe]
    while pending:
        path = pending.pop()
        if path in parse_errors:
            raise ValueError(f"{path}: {parse_errors[path]}")
        for dep in graph[path]:
            if dep not in paths:
                raise ValueError(f"Prérequis absent : {dep}")
            if dep not in selected:
                selected.add(dep)
                pending.append(dep)
    ordered = list(order(selected, graph))

    info = json.loads(command(engine, "--metadata", recipe, cwd=source))
    sidecar = source / sibling(recipe, ".lock")
    old_lock = toml(published / sibling(recipe, ".lock"))
    old_index = {entry["path"]: entry for entry in toml(published / "index.toml").get("recipes", [])}
    fingerprints = {}
    for path in selected:
        adjacent = source / sibling(path, ".lock")
        if adjacent.exists() or adjacent.is_symlink():
            raise ValueError(f"Un verrou généré est présent dans develop : {adjacent}")
        log = results / "preparation.log"
        with log.open("a") as stream:
            fingerprints[path] = command(engine, "--recipe-sha256", path, cwd=source, stderr=stream).strip()
        previous = published / sibling(path, ".lock")
        if toml(previous).get("recipe_sha256") == fingerprints[path]:
            shutil.copyfile(previous, adjacent)
    outputs = {}
    for suite, arch in verified(toml(sidecar)):
        outputs[recipe, suite, arch] = previous_packages(old_index.get(recipe, {}), suite, arch)

    failed = set()
    dependency_pins = {}
    aliases = suite_names()
    requested = set(targets(info, old_lock, aliases))
    consumers = {recipe}
    while True:
        following = {path for path, deps in graph.items() if deps & consumers}
        if following <= consumers:
            break
        consumers.update(following)
    native_arches = set(info.get("arch", []))
    for path in consumers - {recipe}:
        for suite, arch in targets(raw[path], {}, aliases):
            if not native_arches or native_arches & {"all", "any", arch}:
                requested.add((suite, arch))
    for suite, arch in sorted(requested):
        before = sidecar.read_bytes() if sidecar.exists() else None
        stage_name = "prérequis"
        try:
            options = ["--suite", suite, "--arch", arch, "--cache-dir", str(cache)]
            log = results / f"{suite}-{arch}.log"
            with log.open("w") as stream, tempfile.TemporaryDirectory(prefix="catalogue-recipe-") as directory:
                work = Path(directory)
                pins = []
                for dep in ordered:
                    if dep == recipe:
                        continue
                    adjacent = source / sibling(dep, ".lock")
                    signature = dependency_signature(toml(adjacent), suite, arch)
                    if signature is None:
                        print(f"Vérification du prérequis {dep}", file=stream, flush=True)
                        file = work / "dependency.toml"
                        file.write_text(command(engine, "--resolve", *options, dep, cwd=source, stderr=stream))
                        with tempfile.TemporaryDirectory(dir=work) as dependency_output:
                            command(engine, "--lock", "--resolution", file, *options, "--output-dir",
                                    dependency_output, dep, cwd=source, stderr=stream)
                        signature = dependency_signature(toml(adjacent), suite, arch)
                        if signature is None:
                            raise ValueError(f"Prérequis sans verrou vérifié : {dep}")
                    pins.append({"path": dep, "suite": suite, "arch": arch, "sha256": signature})
                previous_pins = [pin for pin in old_index.get(recipe, {}).get("prerequisite_locks", [])
                                 if (pin["suite"], pin["arch"]) == (suite, arch)]
                stage_name = "résolution"
                resolution = command(engine, "--resolve", *options, recipe, cwd=source, stderr=stream)
                candidate = tomllib.loads(resolution)
                previous = toml(sidecar)
                if ((suite, arch) in verified(previous) and outputs.get((recipe, suite, arch))
                        and previous_pins == pins and same_resolution(candidate, previous, suite, arch)):
                    dependency_pins[suite, arch] = pins
                    continue
                stage_name = "build"
                file = work / "resolution.toml"
                file.write_text(resolution)
                artifacts = command(engine, "--lock", "--resolution", file, *options,
                                    "--output-dir", work / "packages", recipe, cwd=source, stderr=stream)
                binaries = public_packages(artifacts, info["pkgname"])
                command(engine, "--validate", recipe, cwd=source, stderr=stream)
                if (suite, arch) not in verified(toml(sidecar)):
                    raise ValueError("Le moteur n’a pas enregistré la cible vérifiée")
                outputs[recipe, suite, arch] = binaries
                dependency_pins[suite, arch] = pins
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            if stage_name == "build":
                if before is None:
                    sidecar.unlink(missing_ok=True)
                else:
                    sidecar.write_bytes(before)
            failed.add((suite, arch))
            record["errors"].append({"suite": suite, "arch": arch, "stage": stage_name, "message": str(error)})

    lock = toml(sidecar)
    if verified(lock) and verified(old_lock) <= verified(lock) and not verified(old_lock) & failed:
        record["lock"] = sidecar.read_text()
        record["entry"] = index_entry(recipe, info, lock, graph, raw, outputs)
        record["entry"]["prerequisite_locks"] = [
            pin for target in sorted(verified(lock))
            for pin in dependency_pins.get(target, [
                pin for pin in old_index.get(recipe, {}).get("prerequisite_locks", [])
                if (pin["suite"], pin["arch"]) == target
            ])
        ]
    elif not record["errors"]:
        record["errors"].append({"stage": "validation", "message": "Aucune cible vérifiée pour cette recette"})


def file_identity(path):
    if path.is_symlink():
        return ("symlink", os.readlink(path))
    if path.is_file():
        with path.open("rb") as stream:
            return (path.stat().st_mode & 0o100, hashlib.file_digest(stream, "sha256").digest())
    return None


def restore_file(root, source, relative):
    dest = root / relative
    dest.parent.resolve().relative_to(root)
    payload = source / relative
    dest.unlink(missing_ok=True)
    if payload.is_file() or payload.is_symlink():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(payload, dest, follow_symlinks=False)


def publish(source, published, work, artifacts, output, engine):
    import tomli_w

    planned = json.loads(work.read_text())
    if (revision(source), revision(published)) != (planned["source"], planned["published"]):
        raise ValueError("Le snapshot des branches a changé depuis la vérification")
    source_recipes, source_graph, source_files, _ = catalogue_paths(source)
    old_recipes, old_graph, old_files, _ = catalogue_paths(published)
    original = toml(published / "index.toml")
    old_entries = {entry["path"]: entry for entry in original.get("recipes", [])}
    if not set(planned["recipes"]) <= source_recipes.keys():
        raise ValueError("Recette sélectionnée absente de develop")
    removed = set(planned["removed"])
    if not removed <= old_recipes.keys() - source_recipes.keys():
        raise ValueError("Suppression de recette incohérente")

    candidates = {}
    errors = defaultdict(list)
    for file in sorted(artifacts.glob("*/result.json")):
        result = json.loads(file.read_text())
        path = result["path"]
        if (path not in planned["recipes"] or path in candidates or path in errors
                or (result["source"], result["published"]) != (planned["source"], planned["published"])):
            raise ValueError(f"Résultat inattendu : {path}")
        errors[path].extend(result["errors"])
        if "entry" in result:
            lock = tomllib.loads(result["lock"])
            entry = result["entry"]
            if (entry["path"] != path or entry["pkgname"] != source_recipes[path]["pkgname"]
                    or not verified(lock) or entry["verified"] != lock["verified"]
                    or entry["pkgver"] != lock["pkgver"]):
                raise ValueError(f"Résultat incohérent : {path}")
            candidates[path] = result
        elif not errors[path]:
            raise ValueError(f"Résultat incomplet : {path}")
    for path in set(planned["recipes"]) - errors.keys():
        errors[path].append({"stage": "runner", "message": "Aucun résultat reçu"})

    # Overlay only the inputs owned by each successful recipe. If validation
    # then detects that a shared input would invalidate another published
    # lock, discard the edits responsible and validate the smaller overlay.
    pending = set(candidates) | removed
    changed = set()
    while True:
        if changed:
            command("git", "reset", "--quiet", "HEAD", "--", *sorted(changed), cwd=published)
            for relative in changed:
                dest = published / relative
                dest.unlink(missing_ok=True)
            tracked = set(command("git", "ls-files", "-z", cwd=published).split("\0")) & changed
            if tracked:
                command("git", "restore", "--worktree", "--", *sorted(tracked), cwd=published)
        affected = defaultdict(set)
        changed = set()
        for path in sorted(pending):
            owned = source_files[path] if path in candidates else {path}
            for relative in owned:
                if file_identity(source / relative) != file_identity(published / relative):
                    restore_file(published, source, relative)
                    changed.add(relative)
                if relative in changed:
                    affected[relative].add(path)
            sidecar = published / sibling(path, ".lock")
            desired = candidates[path]["lock"] if path in candidates else None
            previous = sidecar.read_text() if sidecar.is_file() else None
            if previous != desired:
                sidecar.unlink(missing_ok=True)
                if desired is not None:
                    sidecar.write_text(desired)
                changed.add(sibling(path, ".lock"))
                affected[sibling(path, ".lock")].add(path)

        blocked = defaultdict(set)
        kept = (set(old_entries) | (pending & candidates.keys())) - (pending & removed)
        for path in sorted(kept):
            deps = source_graph[path] if path in pending else old_graph[path]
            if path in pending:
                # The .debscript of a prerequisite is covered by the
                # fingerprint. Its lock must also cover the consumer targets.
                lock = toml(published / sibling(path, ".lock"))
                for dep in deps:
                    available = verified(toml(published / sibling(dep, ".lock")))
                    if not verified(lock) <= available:
                        blocked[path].add(dep)
                closure = set(deps)
                todo = list(deps)
                while todo:
                    for item in source_graph.get(todo.pop(), set()) - closure:
                        closure.add(item)
                        todo.append(item)
                for pin in candidates[path]["entry"]["prerequisite_locks"]:
                    dep = pin["path"]
                    if dep not in closure:
                        raise ValueError(f"Prérequis inattendu pour {path} : {dep}")
                    if dependency_signature(toml(published / sibling(dep, ".lock")),
                                            pin["suite"], pin["arch"]) != pin["sha256"]:
                        blocked[path].add(dep)
            inputs = (source_files[path] if path in pending else old_files[path]) | deps | {sibling(path, ".lock")}
            if path not in pending and not inputs & changed:
                continue
            try:
                command(engine, "--validate", path, cwd=published, stderr=subprocess.PIPE)
            except subprocess.CalledProcessError:
                for relative in inputs & changed:
                    for owner in affected[relative]:
                        blocked[owner].add(path)
                if path in pending:
                    blocked[path].add(path)
        if not blocked:
            break
        for path, consumers in blocked.items():
            errors[path].append({"stage": "publication",
                                 "message": "Conflit d’entrées locales ou de cibles avec " + ", ".join(sorted(consumers))})
        pending.difference_update(blocked)

    entries = {path: record for path, record in old_entries.items() if path not in pending}
    entries.update({path: candidates[path]["entry"] for path in pending & candidates.keys()})
    rows = [entries[path] for path in sorted(entries)]
    if (original or rows) and (original.get("schema"), original.get("recipes")) != (1, rows):
        data = {"schema": 1, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "recipes": rows}
        text = tomli_w.dumps(data)
        if tomllib.loads(text) != data:
            raise ValueError("Le nouvel index TOML ne se relit pas à l’identique")
        (published / "index.toml").write_text(text)
        changed.add("index.toml")
    if changed:
        command("git", "add", "-A", "--", *sorted(changed), cwd=published)
    output.write_text(json.dumps({path: issues for path, issues in errors.items() if issues}, ensure_ascii=False))


def report(path, artifacts=None, infrastructure=None):
    failures = json.loads(path.read_text()) if path.is_file() else {}
    if not path.is_file() and artifacts:
        for result in sorted(artifacts.glob("*/result.json")):
            data = json.loads(result.read_text())
            if data.get("errors"):
                failures[data["path"]] = data["errors"]
    if not failures and not infrastructure:
        return
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write("## Échecs du catalogue Debscript\n\n")
        if infrastructure:
            summary.write(infrastructure + "\n\n")
        for recipe, errors in sorted(failures.items()):
            summary.write(f"### `{recipe}`\n\n")
            for error in errors:
                target = f" ({error['suite']}/{error['arch']})" if "suite" in error else ""
                message = error["message"].replace("\n", " ")[:500]
                summary.write(f"- {error['stage']}{target} — {message}\n")
            summary.write("\n")
        summary.write("Les journaux figurent dans les artefacts `recipe-*` de cette exécution.\n")
    raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    path_arg = lambda value: Path(value).resolve()
    for name, args in (
        ("plan", ("source", "published", "output")),
        ("build-recipe", ("source", "published", "results", "engine", "cache")),
        ("publish", ("source", "published", "work", "artifacts", "output", "engine")),
    ):
        mode = modes.add_parser(name)
        for arg in args:
            mode.add_argument(arg, type=path_arg)
        if name == "plan":
            mode.add_argument("--changed-since")
            mode.add_argument("--iteration", type=int, default=1)
            mode.add_argument("--batch-size", type=int, default=32)
        if name == "build-recipe":
            mode.add_argument("recipe")
    reporting = modes.add_parser("report")
    reporting.add_argument("path", type=path_arg)
    reporting.add_argument("--artifacts", type=path_arg)
    reporting.add_argument("--infrastructure")
    options = vars(parser.parse_args())
    mode = options.pop("mode")
    {"plan": plan, "build-recipe": build_recipe, "publish": publish, "report": report}[mode](**options)


if __name__ == "__main__":
    main()
