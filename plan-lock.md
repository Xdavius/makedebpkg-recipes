# Plan CI, verrous (`.lock`) et index du catalogue

Objectif : automatiser la résolution des versions, la vérification des builds
et la publication du catalogue complet de `makedebpkg-recipes`, sans PR
quotidienne sur la branche de travail.

## 1. Modèle de branches (`develop` → `main`)

- **`develop` (travail humain)** : toutes les modifications manuelles de recettes
  (`.debscript`, patches, fichiers auxiliaires, tests) et toutes les PR
  ciblent `develop`. Aucun fichier `.lock` ni index global n’est commité à la
  main sur `develop`.
- **`main` (catalogue complet publié par la CI)** : contient l’état de `develop`
  augmenté du fichier `<recette>.lock` à côté de chaque `<recette>.debscript`
  et du fichier d’index global du dépôt à la racine.
- **Règle Git** : `develop` ne fusionne jamais `main`. À chaque exécution, la CI
  part de `develop`, réinjecte les `.lock` valides déjà présents sur `main`,
  met à jour uniquement ce qui a changé et validé son build, génère l’index,
  puis pousse directement sur `main` (sans PR).
- **Usage** : un `git clone` par défaut sur `main` (ou le futur wrapper Rust
  qui clone le dossier d’une recette) récupère directement la recette, ses
  fichiers auxiliaires et son `.lock` côte à côte.

## 2. Format des verrous (`.lock`)

Emplacement : `packages/<nom>/<nom>.lock` à côté de `<nom>.debscript`.

- [x] Choisir le format : **TOML** (`packages/<nom>/<nom>.lock`), cohérent
  avec `.debscript`, déjà parsé par `makedebpkg` et lisible en diff Git.
- [ ] Figer le schéma versionné du `.lock` (`schema = 1`) :
  - En-tête : `schema`, `pkgname`, `recipe_sha256` (empreinte du `.debscript` +
    patches/fichiers locaux hors `.lock`), `updated_at`, `pkgver`, `from`.
  - `[source]` : source principale résolue (`kind = "git" | "debian-source" | "apt" | "url" | "manifest" | "static"`, `url`, `ref`, `commit`, ou `source_name`/`source_version`/`dsc_url`/`dsc_sha256`/`files` pour Debian).
  - `[[artifacts]]` : entrées par sous-paquet/architecture (et `suite`
    optionnel si différent selon la suite) : `package`, `arch`, `pkgver`,
    `commit`/`ref` si surchargés, `url`, `sha256`.
  - `[[verified]]` : couples `{ suite, arch, verified_at }` validés par la CI
    avec les **codenames Debian réels** (`trixie`, `forky`, etc.).
- [ ] Couvrir les 6 familles de recettes :
  - **Dépôts APT (`from = "apt"`)** : `brave-latest-deb`, `element-latest-deb`,
    `firefox-latest-deb`, `signal-latest-deb`, `steam-latest-deb`,
    `vscodium-latest-deb` — version, URL exacte du `.deb` et `sha256` issus
    de l’index `Packages`, par paquet et par architecture.
  - **Releases / Tags Git (`git:release`, `git:tag`)** : `mangohud-latest`,
    `distrobox-latest`, `libstrangle-latest`, `xboxctl-latest`,
    `boxbuddy-latest-bin`, `faugus-launcher-latest-deb`, `freetube-latest-deb`,
    `goverlay-latest-deb`, `heroic-games-launcher-latest-deb`, `lutris-latest-deb`
    — tag résolu, commit exact, URL et `sha256` de l’archive/artefact (par
    architecture si nécessaire).
  - **Branches Git (`git:branch:...`)** : `aic8800d80-dkms-git` (`main` +
    `legacy-mcu1`), `it87-dkms-git`, `xonedo-dkms-git`, `makedebpkg`,
    `makedebpkg-pacscript` — commit HEAD exact par branche et version dérivée.
  - **Sources Debian (`from = "sid"`)** : `mesa` et ses prérequis (`libdrm`,
    `venus-protocol`, `wayland-protocols`) — version source Debian complète,
    URLs et `sha256` du `.dsc` et des archives associées (ou référence Snapshot).
  - **URL HTTPS mobile / Manifeste** : `discord-latest-deb` (`from = "url"`,
    version lue dans le `.deb` + `sha256` calculé) et `rust-latest-bin`
    (version + URLs + `sha256` des 6 sorties par architecture).
  - **Statiques / Épinglées** : `debian-backports-repo`,
    `debian-fastforward-repo`, `nvidia-repo`, `debstall` — version et
    empreintes figées, contrôle périodique de validité.
- [ ] Prendre en charge les verrous par sous-paquet (`[package.<nom>]`) et par
  architecture pour les recettes multi-sorties (`brave-latest-deb`,
  `aic8800d80-dkms-git`, `rust-latest-bin`).

## 3. Travaux côté `makedebpkg` (moteur Rust)

- [ ] **Lecture automatique du `.lock`** : lorsqu’un `<recette>.lock` est
  présent à côté de `<recette>.debscript`, `makedebpkg` l’utilise par défaut
  (version, URL/commit exact, contrôle strict du `sha256`) sans réinterroger
  les API distantes. S’il est absent, le comportement actuel (résolution à la
  volée) reste inchangé.
- [ ] **Nouvelles options CLI** :
  - `--resolve` : résout en amont les versions, URLs/commits et empreintes sans
    créer de chroot ni compiler, avec une sortie structurée (JSON) exploitable
    par la CI.
  - `--lock` : ignore l’ancien `.lock` pour la résolution, lance la
    vérification/build, et n’écrit `<recette>.lock` que si le build réussit.
  - `--locked` : exige la présence du `.lock` et échoue s’il est absent ou si
    la source/empreinte diverge.
  - `--no-lock` (ou `--refresh`) : ignore un `.lock` local existant pour tester
    une résolution en direct.
- [ ] **Gestion des échecs et retraits rapides** : signaler clairement toute
  divergence entre une URL/empreinte verrouillée et la ressource distante.
- [ ] **Priorité de suite cible et alias `stable`/`testing`** :
  - Appliquer `--suite` → `target` → config → hôte (suppression du conflit
    bloquant entre `--suite` et `target`).
  - Résoudre les alias symboliques (`stable`, `testing`) vers leur codename
    Debian réel (`trixie`, `forky` via `Codename:` du fichier `Release`) avant
    de nommer les bases de chroot, d’écrire les `.lock` ou de générer l’index.
- [ ] **Surcharges par suite dans un même `.debscript`** : étudier des
  sections `[target.<codename>]` (ex. `[target.trixie]` pour `patches`,
  `makedepends`, `extradepends`) afin d’éviter de dupliquer toute une recette
  entre `trixie` et `forky`.
- [ ] **Manifeste Rust** : supporter `channel-rust-stable.toml` pour résoudre
  ensemble les 6 sorties de `rust-latest-bin` et leurs empreintes.

## 4. Travaux côté CI (runner Debian Stable)

- [ ] **Runner Debian Stable** : profiter de `mmdebstrap` + `OverlayFS` natifs
  et, si le runner est persistant, conserver `--prepare-bases` et le cache APT
  entre les exécutions.
- [ ] **Déclencheurs et matrice de suites** : `push` sur `develop`, `schedule`
  périodique (ex. quotidien) et `workflow_dispatch`. Piloter la matrice avec
  `stable` et `testing` (résolus en codenames réels `trixie`/`forky` au début
  du run) pour ne pas modifier le workflow à chaque sortie Debian.
- [ ] **Pipeline de mise à jour** :
  1. Récupérer `develop` et réinjecter les `.lock` existants depuis `main`
     pour servir de référence au diff.
  2. Exécuter `makedebpkg --resolve` et comparer avec le `.lock` réinjecté
     (version/commit/SHA-256 amont **et** empreinte des fichiers locaux de la
     recette sur `develop`). Si rien n’a changé, ne pas reconstruire et
     conserver le `.lock` tel quel.
  3. Ne lancer la vérification par build (`makedebpkg --lock`) **que pour les
     recettes dont l’amont ou les fichiers locaux ont changé**, sur leurs cibles
     déclarées et en respectant l’ordre des prérequis locaux (ex. groupe `mesa`).
  4. **Politique d’échec** : si un build échoue, conserver l’ancien `.lock`
     valide sur `main` pour ne pas casser les clients, et remonter l’erreur
     dans le *Job Summary* (ou une alerte dédiée).
  5. Générer l’index global du dépôt et pousser le tout sur `main`.
- [ ] Gérer les architectures non natives du runner (ex. `i386` fonctionne en
  chroot sur `amd64` ; définir la stratégie de vérification pour `arm64`).

## 5. Index global du dépôt

- [x] Format et emplacement : **`index.json`** à la racine de `main`
  (remplace `candidates.index` et `srclist` de `BACKUP/`), aligné avec le
  [plan du client Rust](../client/apps/debstall-rs/plan-lite.md#1-catalogue-et-sélection).
- [ ] Schéma cible (`schema = 1`, `generated_at`, `recipes[]`) contenant par
  recette :
  - `pkgname`, `path`, `type`, `from`, `pkgver` (résolu depuis le `.lock`),
    `pkgdesc`, `homepage`, `license`
  - `target` (si fixé), `arch` (déclarées) et `verified` (`[{ suite, arch }]`
    en codenames réels issus du `.lock`)
  - `required_repositories` (`extradepends` pointant vers des `-repo`) et
    `local_prerequisites` (dépendances vers d’autres recettes locales)
  - `packages[]` : sorties binaires produites (`name`, `pkgver` propre au
    sous-paquet si différent, `arch`, `optional_group`)
- [ ] Écrire un générateur d’index qui combine les métadonnées statiques de
  `makedebpkg` et les `.lock` validés, avec validation de schéma en CI.
