# AIC8800D80 USB Wi-Fi et Bluetooth

La recette suit `main` et `legacy-mcu1`. Chaque variante facultative combine
le pilote et le firmware issus du même commit et prend une version calculée à
partir de sa branche. Les deux paquets sont incompatibles entre eux.

## Identifier la variante

La révision figure dans le journal du noyau après l’initialisation de
l’adaptateur. Depuis la racine du catalogue, sur la machine équipée de
l’adaptateur :

```sh
sudo journalctl -k -b --no-pager -o cat |
  packages/aic8800d80-dkms-git/aic8800d80-detect
```

| Résultat du script | Paquet Debian |
| --- | --- |
| `main` (MCU0) | `aic8800d80-mcu0-dkms` |
| `legacy-mcu1` (`chip_id=7, chip_mcu_id=1`) | `aic8800d80-mcu1-dkms` |

Si la révision manque, activer les traces et reproduire l’initialisation
comme indiqué dans le
[diagnostic amont](https://github.com/shenmintao/aic8800d80#diagnostic-logging).

## Construire la variante choisie

```sh
makedebpkg --suite trixie --output-dir ./paquets \
  --package aic8800d80-mcu1-dkms \
  packages/aic8800d80-dkms-git/aic8800d80-dkms-git.debscript
```

Pour MCU0, utiliser `--package aic8800d80-mcu0-dkms`. Le moteur récupère
et construit uniquement la variante demandée.

## Installer le paquet produit

Installer le `.deb` avec APT sur la machine cible. APT résout la dépendance
au méta-paquet d’en-têtes du noyau. DKMS utilise les en-têtes correspondant
à la version du noyau pour compiler les modules.

Après avoir branché l’adaptateur, la commande `sudo aic8800d80-detect --journal`
affiche le profil indiqué par les messages du noyau depuis le démarrage.
Elle laisse le pilote et le firmware en place.

Avant de remplacer une ancienne installation manuelle, la retirer selon ses
instructions et vérifier les anciens fichiers sous `/lib/firmware/aic8800*`
et les règles sous `/etc/udev/rules.d/`. Débrancher l’adaptateur pendant
le changement de variante, puis redémarrer pour recharger le pilote et le
firmware ensemble.

Le matériel Bluetooth utilise le module `btusb` du noyau. Le paquet livre
aussi le module complémentaire AIC pour les appareils USB concernés. Les
règles udev reprennent la commutation USB de la branche choisie.

[Projet amont](https://github.com/shenmintao/aic8800d80) ·
[Retour d’essai AX902 MCU1 sur Debian 13](https://github.com/shenmintao/aic8800d80/issues/110)
