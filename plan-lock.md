# Plan CI, verrous (`.lock`) et index du catalogue

Objectif : automatiser la résolution des versions, la vérification des builds
et la publication du catalogue complet de `makedebpkg-recipes`, sans PR
quotidienne sur la branche de travail.

Le catalogue publié contient un `.lock` par `.debscript` et un `index.toml`
global. Le moteur lit le verrou à côté du Debscript. Le client lit l’index
pour rechercher les recettes et afficher les versions vérifiées.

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
- **Usage** : un clone de `main` fournit la recette, ses fichiers auxiliaires
  et son `.lock` côte à côte. Le client peut actualiser son catalogue avec une
  seule lecture d’`index.toml`, puis récupérer les fichiers nécessaires au
  build depuis le commit qui a fourni l’index.

## 2. Format des verrous (`.lock`)

Emplacement : `packages/<nom>/<nom>.lock` à côté de `<nom>.debscript`.

- [x] Choisir le format **TOML**, comme pour les `.debscript`.
- [ ] Figer le schéma versionné (`schema = 1`). Le moteur lit d’abord le
  `.debscript`, qui fournit `pkgname`, `from`, `type`, les cibles et les autres
  champs déclaratifs. Le `.lock` complète la recette avec les résultats de la
  résolution et de la vérification en CI. Les valeurs d’entrée déjà fixées,
  comme un `sha256` littéral, viennent de la recette.
  - En-tête commun : `schema`, `recipe_sha256` (empreinte du `.debscript` et de
    ses entrées locales hors `.lock`), `updated_at` et `pkgver`. Le verrou
    contient toujours la version vérifiée, y compris si elle est fixée dans
    le `.debscript`. Un sous-paquet précise son `pkgver` s’il diffère.
  - Réutiliser `source` et `sha256` pour les valeurs obtenues à partir d’un
    index, d’une release ou d’une empreinte distante. Une URL résolue se note
    `source`, comme dans la recette.
  - Reprendre `[package.<nom>]`, `[sources.<nom>]`, `[git_sources.<nom>]`
    et les clés d’architecture (`source.amd64`, `sha256.amd64`, etc.) selon la
    recette. Placer une valeur commune au niveau partagé et écrire les
    surcharges uniquement là où la résolution diffère. Pour une résolution
    propre à une suite, reprendre cette structure sous `[target.<codename>]`.
  - Ajouter `commit` et, lorsqu’il a été résolu, `ref` pour Git. Le moteur
    déduit le mode d’acquisition à partir de `from` et des champs de la recette.
    Pour les sources Debian, `source` et `sha256` désignent le `.dsc` résolu,
    et `[sources.<fichier>]` contient les URLs et empreintes des fichiers associés.
  - `[[verified]]` enregistre `suite`, `arch` et `verified_at` pour chaque cible
    validée par la CI, avec les codenames Debian réels (`trixie`, `forky`, etc.).
  - Voir [sample.lock](sample.lock) pour un exemple de sous-paquets et la
    variante `from = "url"`. Pour cette variante, l’URL reste dans le `.debscript`.
- [ ] Couvrir les familles de recettes :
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
  - **URL HTTPS mobile (`from = "url"`)** : `discord-latest-deb`. Le `.lock`
    indique au client la version lue dans le fichier effectivement vérifié,
    son empreinte et la date de vérification. Il sert au catalogue uniquement.
    Le moteur récupère le fichier courant à l’URL déclarée dans la recette.
  - **Manifeste** : `rust-latest-bin` — version, URLs et `sha256` des 6 sorties
    par architecture.
  - **Statiques / Épinglées** : `debian-backports-repo`,
    `debian-fastforward-repo`, `nvidia-repo`, `debstall` — version et
    empreintes figées, contrôle périodique de validité.
- [ ] Prendre en charge les verrous par sous-paquet (`[package.<nom>]`) et par
  architecture pour les recettes multi-sorties (`brave-latest-deb`,
  `aic8800d80-dkms-git`, `rust-latest-bin`).

## 3. Travaux côté `makedebpkg` (moteur Rust)

- [ ] **Comportement par défaut** : `makedebpkg chemin/recette.debscript`
  cherche `chemin/recette.lock` sur disque, quelle que soit la branche.
  - **Verrou présent** : le moteur lit le fichier local, utilise les sources
    verrouillées et vérifie leurs empreintes, sauf pour `from = "url"`.
  - **Verrou absent** : le moteur continue avec le comportement habituel et
    résout les sources à la volée. L’absence de verrou est un cas normal,
    notamment pour les recettes de travail sur `develop`. La CI génère les
    verrous lors de la publication sur `main`.
  - **Exception `from = "url"`** : le moteur utilise toujours le fichier courant
    à l’URL. Le `.lock` sert au catalogue et un écart avec la version ou
    l’empreinte observée par la CI ne fait pas échouer le build.
- [ ] **Nouvelles options CLI** :
  - `--resolve` : résout les versions, URLs, commits et empreintes amont et
    calcule l’empreinte des fichiers locaux. Pour `from = "url"`, il récupère
    le fichier courant, en lit la version et calcule son SHA-256. Il produit
    un résultat TOML sans créer de chroot ni lancer de build.
  - `--lock` : construit avec la résolution TOML issue de `--resolve` quand la
    CI la fournit. En invocation autonome, il résout les sources lui-même.
    Il écrit `<recette>.lock` après réussite du build. Pour `from = "url"`, il
    utilise toujours l’URL courante et relève la version et l’empreinte du
    fichier réellement utilisé.
  - `--locked` : exige la présence du `.lock` et échoue s’il est absent ou si
    la source/empreinte diverge. Pour `from = "url"`, le moteur utilise
    l’URL courante même avec `--locked`, que le `.lock` soit présent ou absent.
  - `--no-lock` : force la résolution à la volée quand un `.lock` est déjà
    présent, par exemple pour tester une recette depuis `main`. `--refresh`
    conserve son rôle d’actualisation du cache de métadonnées.
- [ ] **Gestion des échecs et retraits rapides** : signaler clairement toute
  divergence entre une URL/empreinte verrouillée et la ressource distante
  pour les sources dont le verrou sert au build.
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
- [ ] **Pipeline de mise à jour en trois étapes** :
  1. **Résoudre.** Partir de `develop` et lire les verrous publiés sur `main`.
     `makedebpkg --resolve` produit un fichier TOML temporaire pour chaque
     recette et cible. La CI compare les versions, commits et SHA-256 amont,
     ainsi que l’empreinte des fichiers locaux, avec le verrou publié. Elle
     retient les recettes nouvelles ou modifiées et les cibles encore jamais
     vérifiées. Pour `from = "url"`, un nouveau SHA-256 suffit même si la
     version est identique.
  2. **Construire et vérifier.** Pour les recettes et cibles retenues,
     `makedebpkg --lock` reçoit le fichier produit à l’étape 1 et lance le
     build dans l’ordre des prérequis locaux (ex. groupe `mesa`). Le fichier
     temporaire est accessible dans le même job ou transmis comme artefact
     de la même exécution CI entre deux jobs. Un build réussi produit les
     `.deb` pour la vérification et le nouveau `.lock`. Pour `from = "url"`,
     le moteur utilise l’URL courante et consigne dans le verrou la version,
     le SHA-256 et la date de vérification du fichier réellement construit.
  3. **Résumer et publier.** Le *Job Summary* liste les recettes mises à jour,
     celles déjà à jour et les échecs avec la suite, l’architecture et un
     lien vers le journal du build. Générer `index.toml` avec les résultats
     validés. En cas d’échec, reprendre l’entrée précédente et ses fichiers
     publiés (recette, entrées locales et `.lock`). Une nouvelle recette
     entre dans l’index après sa première validation. Publier automatiquement
     sur `main` les changements validés, avec leurs verrous et l’index.
- [ ] Gérer les architectures non natives du runner (ex. `i386` fonctionne en
  chroot sur `amd64` ; définir la stratégie de vérification pour `arm64`).

## 5. Index global du dépôt

`index.toml` expose le dernier état validé de chaque recette. La CI consigne
les échecs de mise à jour dans son résumé d’exécution.

- [x] Format et emplacement : **`index.toml`** à la racine de `main`
  (remplace `candidates.index` et `srclist` de `BACKUP/`), aligné avec le
  [plan du client Rust](../client/apps/debstall-rs/plan-lite.md#1-catalogue-et-sélection).
- [ ] Schéma cible (`schema = 1`, `generated_at`, `[[recipes]]`) contenant par
  recette :
  - `pkgname`, `path`, `type`, `from`, `pkgdesc`, `homepage`, `license` et
    `pkgver` (version vérifiée reprise du `.lock` pour la lecture côté client)
  - Pour `from = "url"`, exposer `verified_at` pour chaque cible afin que le
    client puisse dater la version observée.
  - `target` (si fixé), `arch` (déclarées) et `verified` (`[{ suite, arch }]`
    en codenames réels issus du `.lock`)
  - `required_repositories` (`extradepends` pointant vers des `-repo`) et
    `local_prerequisites` (dépendances vers d’autres recettes locales)
  - `[[recipes.packages]]` pour les sorties binaires produites (`name`, `pkgver` propre au
    sous-paquet si différent, `arch`, `optional_group`)
- [ ] Écrire un générateur d’index qui combine les métadonnées statiques de
  `makedebpkg` et les `.lock` validés, avec validation de schéma en CI.
