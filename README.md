# makedebpkg Recipes

Recettes personnelles pour Debian. Certaines nécessitent des bibliothèques
multiarch ou des en-têtes de noyau. Vérifiez la compatibilité avec votre système
avant de les installer. Pour libstrangle, l’architecture i386 doit déjà être activée sur un hôte amd64.
MangoHud utilise une [recette debscript unique](packages/mangohud-latest/README.md),
compilée nativement dans les chroots amd64/i386 par le moteur Rust autonome.

## Construire un paquet

Depuis la racine du dépôt, utilisez directement le moteur `makedebpkg`.
Par exemple, pour libstrangle sur Debian 13 :

```sh
makedebpkg --validate packages/libstrangle-latest/libstrangle-latest.debscript
makedebpkg --suite trixie --arch amd64 packages/libstrangle-latest/libstrangle-latest.debscript
```

## Entretenir les recettes

Les modifications de recettes se préparent sur la branche `develop`.

Commencer par `pkgname`, puis `from` et `source` quand ils s’appliquent.
Enchaîner avec le type et la version, la suite et les sorties, la description,
puis la construction, les dépendances et les fichiers installés. Omettre
`target` lorsque la suite peut venir de la ligne de commande, de la
configuration ou de l’hôte. La priorité est `--suite`, puis `target`, la
configuration et enfin la suite de l’hôte.

Les noms de recettes indiquent leur mode d’acquisition et de suivi. Les suffixes
suivants sont recommandés.

| Suffixe | Signification |
| --- | --- |
| `-latest` | Compilation de la dernière release stable Git ou du dernier tag versionné |
| `-git` | Suivi de HEAD ou d’une branche Git |
| `-bin`, `-deb`, `-appimage` | Artefact à version fixe |
| `-latest-bin`, `-latest-deb`, `-latest-appimage` | Dernier artefact de release stable ou du dernier tag versionné |
| `-latest-deb` avec `from = "apt"` | Dernier paquet binaire issu d’un index Packages HTTPS |
| `-latest-deb` avec `from = "url"` | Installateur HTTPS à URL mobile, version lue dans le .deb (Discord) |
| `-latest-appimage` avec `from = "url"` | URL HTTPS mobile, version lue dans `X-AppImage-Version` |
| `-dkms`, `-dkms-git` | Module à version fixe ou suivi d’une branche Git |
| `-repo` | Configuration d’un dépôt APT |

Le nom de la recette identifie `pkgname`, le dossier du catalogue et le fichier
Debscript. Le champ `packages` conserve le nom des paquets Debian produits.
Par exemple, la recette `mangohud-latest` produit `mangohud` et la recette
`lutris-latest-deb` produit `lutris`. Le guide Debscript décrit les champs
correspondants.

Le moteur makedebpkg compile les recettes dans un chroot propre par défaut. Une recette
Debscript vit dans `packages/<nom>/<nom>.debscript`, avec ses fichiers
auxiliaires déclarés directement dans la recette. Le modèle `sample.debscript`
et le [guide Debscript de makedebpkg](https://github.com/Xdavius/makedebpkg/blob/main/docs/DEBSCRIPT.md) décrivent le format.
Le dossier `BACKUP/` conserve les anciennes recettes, les outils Pacscript,
la CI Repology et les éléments du catalogue du client Bash. Le futur client
Rust disposera de son propre catalogue.

## Veille et mises à jour Repology

Les Debscripts avec des URL d’artefacts directes et `pkgver = "latest"` résolvent leur version lors de
la construction à partir de `repology = ["project: nom-repology"]`. Les
recettes Git avec `from = "git:release"` suivent les releases stables.
`from = "git:tag"` suit le dernier tag versionné dans l’ordre de version Git,
préversions comprises, et sa release GitHub pour les artefacts.
Les références Git mobiles acceptent `pkgver = "latest"`. Un tag exact
(`git:tag:<nom>`) ou un commit (`git:commit:<id>`) exige un `pkgver` fixe et
le SHA-256 des sources.
`from = "apt"` avec `type = "deb"` lit directement un index Packages HTTPS
pour résoudre la dernière version et vérifier le SHA256 du paquet binaire.
Une recette peut regrouper plusieurs paquets indépendants avec un index commun
ou une source propre à chaque `[package.NOM]` (Brave Stable, Beta, Nightly
et leur dépendance commune `brave-keyring`).
Le moteur résout et reconditionne chaque paquet avec sa propre version.
Une URL HTTPS mobile pour un `.deb` avec `pkgver = "latest"` et
`sha256 = "skip"` suit la version lue du paquet. Le SHA256 calculé vérifie
l’intégrité du cache ; l’authenticité du téléchargement repose sur HTTPS.
Les recettes à version fixe doivent être mises à jour explicitement.

## Vérification et publication du catalogue

Le workflow [Catalogue Debscript](.github/workflows/catalogue.yml) s’exécute
sur les pushes vers `develop` qui touchent `packages/`, chaque jour à
03 h 37 UTC et à la demande. Sur un push, il compare les deux commits pour
cibler les Debscripts et les entrées locales modifiés, puis leurs dépendants.
Chaque passage sélectionne jusqu’à 32 recettes et lance au plus huit jobs en
parallèle. Le passage quotidien alterne les tranches du catalogue pour
rattraper les recettes hors du passage ciblé.
Le mode manuel `smoke_only` vérifie le parcours natif
`--resolve` → `--lock --resolution` → `--locked` dans un chroot Debian.

La CI vise Debian stable et testing, en amd64 et en i386 pour les recettes
qui déclarent cette architecture. Les recettes à suite fixe gardent leur
cible. Chaque recette produit son résultat et ses journaux dans son artefact
`recipe-*`. Le job de publication traite les résultats même si des recettes
échouent. Un seul job final regroupe les échecs par recette et cible dans le
résumé du workflow. La CI n’envoie pas de mail par recette. Les architectures
arm64 restent déclarées dans les métadonnées et attendent un runner adapté.

Le job de publication avance `main` avec les recettes validées, leurs
`.lock` et `index.toml`. Il vérifie les commits, les verrous des prérequis
et l’empreinte des entrées locales avant d’avancer la branche. Une recette
en échec conserve son état antérieur. Si le nouveau fichier d’une recette
rend périmé un autre verrou publié, sa publication est différée. Le job seul
reçoit la clé de déploiement du dépôt via
le secret `CATALOGUE_DEPLOY_KEY` de l’environnement GitHub
`catalogue-publication`. La règle **Protect Main** autorise cette
publication directe. La règle **Protect Main History** protège la branche
contre les force-push et les suppressions, y compris pour la clé.
