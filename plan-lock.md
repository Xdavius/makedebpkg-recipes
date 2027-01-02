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
- **`main` (catalogue complet publié par la CI)** : contient le dernier état
  validé des recettes proposées sur `develop`, avec un fichier `<recette>.lock`
  à côté de chaque `<recette>.debscript` et l’index global à la racine.
- **Règle Git** : `develop` ne fusionne jamais `main`. À chaque exécution, la CI
  part de `develop`, réinjecte les `.lock` valides déjà présents sur `main`,
  met à jour uniquement ce qui a changé et validé son build, génère l’index,
  puis pousse directement sur `main` (sans PR).
- **Usage** : un clone de `main` fournit la recette, ses fichiers auxiliaires
  et son `.lock` côte à côte. Le client peut actualiser son catalogue avec une
  seule lecture d’`index.toml`, puis récupérer les fichiers nécessaires au
  build depuis le commit qui a fourni l’index.

## 2. Format des verrous (`.lock`)

Le `.lock` reprend le chemin du `.debscript` avec l’extension `.lock`.
Cela vaut aussi pour les recettes imbriquées, par exemple
`packages/mesa/libdrm/libdrm-backport.lock`.

- [x] Choisir le format **TOML**, comme pour les `.debscript`.
- [x] Figer le schéma versionné (`schema = 1`). Le moteur lit d’abord le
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
    Appliquer les niveaux commun, sous-paquet, suite, puis sous-paquet dans
    la suite. À chaque niveau, la clé de l’architecture choisie prime sur
    la clé `all`.
  - Ajouter `commit` et, lorsqu’il a été résolu, `ref` pour Git. Le moteur
    déduit le mode d’acquisition à partir de `from` et des champs de la recette.
    Pour les sources Debian, `source` et `sha256` désignent le `.dsc` résolu,
    et `[sources.<fichier>]` contient les URLs et empreintes des fichiers associés.
  - `[[verified]]` enregistre `suite`, `arch` et `verified_at` pour chaque cible
    validée par la CI, avec les codenames Debian réels (`trixie`, `forky`, etc.).
    Une cible est le couple `(suite, arch)` de l’environnement de build.
    Un paquet de sortie `Architecture: all` ne change pas cette valeur.
  - Une empreinte `recipe_sha256` couvre une seule révision des entrées locales
    de la recette. Si elle change, les validations de l’ancien verrou ne sont
    pas réutilisables pour cette révision. Si seule la résolution amont change,
    une validation reste réutilisable quand les entrées résolues pour cette
    cible sont identiques.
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
- [x] Prendre en charge les verrous par sous-paquet (`[package.<nom>]`) et par
  architecture pour les recettes multi-sorties (`brave-latest-deb`,
  `aic8800d80-dkms-git`, `rust-latest-bin`).

## 3. Travaux côté `makedebpkg` (moteur Rust)

- [x] **Comportement par défaut** : `makedebpkg chemin/recette.debscript`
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
- [x] **Nouvelles options CLI** :
  - `--resolve` : résout les versions, URLs, commits et empreintes amont et
    calcule l’empreinte des fichiers locaux. Pour `from = "url"`, il récupère
    le fichier courant, en lit la version et calcule son SHA-256. Il produit
    un résultat TOML sans créer de chroot ni lancer de build.
  - `--lock` : construit avec la résolution TOML issue de `--resolve` quand la
    CI la fournit avec `--resolution FICHIER`. En invocation autonome, il
    résout les sources lui-même.
    Il écrit `<recette>.lock` après réussite du build. Pour `from = "url"`, il
    utilise toujours l’URL courante et relève la version et l’empreinte du
    fichier réellement utilisé.
  - `--locked` : exige la présence du `.lock` et échoue s’il est absent ou si
    la source/empreinte diverge. Pour `from = "url"`, le moteur utilise
    l’URL courante même avec `--locked`, que le `.lock` soit présent ou absent.
  - `--no-lock` : force la résolution à la volée quand un `.lock` est déjà
    présent, par exemple pour tester une recette depuis `main`. `--refresh`
    conserve son rôle d’actualisation du cache de métadonnées.
- [x] **Gestion des échecs et retraits rapides** : signaler clairement toute
  divergence entre une URL/empreinte verrouillée et la ressource distante
  pour les sources dont le verrou sert au build.
- [x] **Priorité de suite cible et alias `stable`/`testing`** :
  - Appliquer `--suite` → `target` → config → hôte (suppression du conflit
    bloquant entre `--suite` et `target`).
  - Résoudre les alias symboliques (`stable`, `testing`) vers leur codename
    Debian réel (`trixie`, `forky` via `Codename:` du fichier `Release`) avant
    de nommer les bases de chroot, d’écrire les `.lock` ou de générer l’index.
- [ ] **Surcharges par suite dans un même `.debscript`** : étudier des
  sections `[target.<codename>]` (ex. `[target.trixie]` pour `patches`,
  `makedepends`, `extradepends`) afin d’éviter de dupliquer toute une recette
  entre `trixie` et `forky`.
- [x] **Manifeste Rust** : supporter `channel-rust-stable.toml` pour résoudre
  ensemble les 6 sorties de `rust-latest-bin` et leurs empreintes.

## 4. Travaux côté CI (runner Debian Stable)

- [ ] **Runner Debian Stable** : profiter de `mmdebstrap` + `OverlayFS` natifs
  et, si le runner est persistant, conserver `--prepare-bases` et le cache APT
  entre les exécutions.
- [x] **Déclencheurs et matrice de suites** : `push` sur `develop`, `schedule`
  périodique (ex. quotidien) et `workflow_dispatch`. Piloter la matrice avec
  `stable` et `testing` (résolus en codenames réels `trixie`/`forky` au début
  du run) pour ne pas modifier le workflow à chaque sortie Debian.
  Les pushes qui touchent `packages/` ciblent les Debscripts et les entrées
  locales modifiés, ainsi que leurs dépendants. Les passages quotidiens
  tournent dans les tranches du catalogue.
- [ ] **Pipeline de mise à jour en trois étapes** :
  1. **Résoudre.** Partir de `develop` et lire les verrous publiés sur `main`.
     `makedebpkg --resolve` produit un fichier TOML temporaire pour chaque
     recette et cible. La CI compare les versions, commits et SHA-256 amont,
     ainsi que l’empreinte des fichiers locaux, avec le verrou publié. Elle
     retient les recettes nouvelles ou modifiées et les cibles encore jamais
     vérifiées. Pour `from = "url"`, un nouveau SHA-256 suffit même si la
     version est identique. Les dates de résolution et de vérification ne
     participent pas à la comparaison. Une résolution différente pour un
     prérequis local déclenche aussi la vérification des recettes qui
     l’utilisent sur cette cible.
  2. **Construire et vérifier.** Pour les recettes et cibles retenues,
     `makedebpkg --lock` reçoit le fichier produit à l’étape 1 et lance le
     build dans l’ordre des prérequis locaux. Le fichier
     temporaire est accessible dans le même job ou transmis comme artefact
     de la même exécution CI entre deux jobs. Un build réussi produit les
     `.deb` pour la vérification et le nouveau `.lock`. Pour `from = "url"`,
     le moteur utilise l’URL courante et consigne dans le verrou la version,
     le SHA-256 et la date de vérification du fichier réellement construit.
  3. **Résumer et publier.** Le *Job Summary* liste les recettes mises à jour,
     celles déjà à jour et les échecs avec la suite, l’architecture et un
     lien vers le journal du build. Générer `index.toml` avec les résultats
     validés. Une mise à jour peut remplacer l’état publié d’une recette
     quand toutes les cibles précédemment publiées sont couvertes par une
     validation encore applicable ou par un nouveau build réussi. Si une
     cible requise échoue, reprendre l’entrée précédente et ses fichiers
     publiés (recette, entrées locales et `.lock`). L’échec d’une nouvelle
     cible laisse cette cible hors de `verified`. Une nouvelle recette entre
     dans l’index après sa première validation. Publier automatiquement sur
     `main` les changements validés, avec leurs verrous et l’index, dans un
     même commit.
- [ ] Gérer les architectures non natives du runner (ex. `i386` fonctionne en
  chroot sur `amd64` ; définir la stratégie de vérification pour `arm64`).

### Exécution par recette pour les grands catalogues

- [x] Identifier chaque unité de travail par le chemin du `.debscript`.
  Deux Debscripts dans le même dossier ont chacun leur résolution, leur
  résultat et leur verrou. Les couples suite et architecture restent des
  validations de cette recette.
- [x] Borner le nombre de recettes par passage. Les pushes
  ajoutent les recettes touchées et les dépendants qui doivent être revérifiés.
  Le passage quotidien ajoute les recettes dont le contrôle amont est dû.
  Démarrer au plus 32 recettes par passage avec huit jobs simultanés.
  Conserver les résultats réussis dans des artefacts par recette.
- [ ] Utiliser le graphe des prérequis pour ordonner les builds. Un prérequis
  déjà vérifié pour la même résolution et la même cible peut fournir ses
  binaires au build suivant. Un échec bloque ses dépendants directs et
  transitifs, tandis que les recettes indépendantes continuent.
- [x] Sélectionner les recettes publiables individuellement à la fin du
  passage. Sérialiser les écritures sur `main` et appliquer chaque résultat
  au snapshot vérifié, en mettant à jour la recette, ses entrées locales,
  son verrou et son entrée dans `index.toml`. Vérifier les empreintes et les
  verrous de prérequis au moment de publier.
  Si une entrée locale partagée change et rend périmé le verrou d’une autre
  recette publiée, attendre sa validation avant de remplacer cette entrée.
- [x] Consolider les échecs dans un seul résumé du workflow, après la
  publication des recettes validées. Les journaux restent par recette.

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
- [x] Écrire un générateur d’index qui combine les métadonnées statiques de
  `makedebpkg` et les `.lock` validés, avec validation de schéma en CI.

## 6. Validation côté moteur

- [x] Figer le schéma 1 avec des exemples pour une recette à URL mobile, un
  artefact APT décliné par architecture et une recette à plusieurs références
  Git comme `aic8800d80-dkms-git`. Préciser l’héritage des valeurs entre les
  niveaux commun, suite, sous-paquet et architecture.
- [x] Calculer `recipe_sha256` avec `makedebpkg --recipe-sha256` à partir des
  entrées locales déclarées. Couvrir le chemin relatif, le contenu et le bit
  d’exécution du propriétaire suivi par Git. Vérifier qu’un déplacement du clone conserve l’empreinte et
  qu’un changement de patch la modifie.
- [x] Lire et vérifier le schéma 1 dans `makedebpkg --validate`. Contrôler les
  cibles vérifiées et signaler un verrou périmé quand le fichier est présent.
- [x] Valider les champs de résolution et appliquer les valeurs verrouillées
  à l’acquisition des sources. Vérifier que Discord continue à utiliser son
  URL courante. Écrire le verrou atomiquement après le build.
- [ ] Rejouer `--resolve`, `--lock --resolution` puis `--locked` sur un runner
  Debian qui autorise la création des chroots. Vérifier la réutilisation des
  sources et la conservation d’un verrou valide après un échec.
