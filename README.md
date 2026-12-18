# nanoflipper

Dynamique moléculaire dans le navigateur, sur les machines Slurm du labo : construire un système, lancer et suivre
des simulations GROMACS, voir les machines et leurs GPU, et piloter le tout depuis une IA par MCP.

Version **1.0.0rc2** : tout est développé et testé hors du labo ; elle devient 1.0.0 une fois validée sur les
serveurs avec la [check-list de mise en service](docs/MISE-EN-SERVICE.md).

- [Guide d'utilisation](docs/GUIDE.md)
- [Mise en service sur les serveurs, avec la check-list de test](docs/MISE-EN-SERVICE.md)
- [Plan d'origine et choix de conception](docs/PLAN.md)

## Ce que fait nanoflipper

| | |
|---|---|
| **Construire** | Un **éditeur de scène 3D** tout-atome : on ajoute des protéines (fichier PDB, code PDB ou OPM), on les déplace et on les tourne à la souris, la bicouche et la boîte d'eau suivent ; AmberTools construit la scène telle qu'elle est dessinée (ff14SB ou ff19SB, Lipid21), convertie pour GROMACS avec son protocole d'équilibration. Et deux assistants : protéine soluble (GROMACS seul), membrane Martini 3 (insane, martinize2). |
| **Importer** | Une archive CHARMM-GUI déposée dans le navigateur, ou un dossier du serveur : structure, topologie, index et étapes sont reconnus. |
| **Lancer** | Une lane par machine, par `ssh` puis `sbatch`, avec les logiciels du registre du labo. Placement automatique sur la machine qui a de la place, quota par personne. |
| **Durer** | Les longues simulations se découpent en jobs sous la limite de temps et s'enchaînent seules. Arrêt propre, reprise au point de contrôle, prolongation. |
| **Suivre** | Avancement, ns/jour, temps restant ; courbes de température, pression, énergie, densité, boîte ; journal ; dernière image en 3D pendant le calcul. |
| **Machines** | Les cartes graphiques de chaque machine (charge, mémoire, qui s'en sert) et sa file Slurm. |
| **Comptes** | Ceux de CryoPlug : rien à créer, pas de mot de passe propre. Projets partagés entre membres. |
| **IA** | Un serveur MCP de 21 outils et une skill : un agent regarde, construit, lance, suit, arrête et prolonge, avec les droits de la personne. Il ne supprime rien et n'exécute aucune commande. |

Rien n'est installé sur les machines de calcul : un job est un script bash, écrit dans le dossier de la simulation
sur le stockage partagé, qui rend compte par des fichiers. Rien n'est jamais supprimé du disque.

## Essayer en local

```bash
python3 -m venv .venv && . .venv/bin/activate
```

```bash
pip install -e ".[test]"
```

```bash
nanoflipper init
```

`init` écrit `~/.nanoflipper/config.toml`. Y indiquer dans `[server] import_roots` les dossiers d'où l'on peut
importer, puis :

```bash
nanoflipper fetch-viewer
```

```bash
nanoflipper check
```

```bash
nanoflipper start
```

L'interface est sur <http://127.0.0.1:39600>. La lane locale demande `gmx` dans le `PATH`. Sans GROMACS, les faux
exécutables des tests permettent de parcourir l'interface :

```bash
PATH="$PWD/tests/fakes/bin:$PATH" nanoflipper start
```

Un jeu d'entrées qui tourne en quelques secondes avec un vrai GROMACS (bicouche jouet, sans champ de force à
télécharger) :

```bash
python tests/toy_bilayer.py ~/nanoflipper_inputs/toy-bilayer 50000
```

## Comment ça marche

```
navigateur, agent MCP ──► serveur nanoflipper (FastAPI, SQLite) ──► lane ──► job.sh ──► gmx, tleap, packmol-memgen, insane…
                                  ▲                                             │
                                  └──────── events.tsv, job.log, *.log, *.edr ◄─┘     (dossier de la simulation)
```

- **Le job est un script bash** écrit par le serveur à chaque lancement. Les lignes `#SBATCH` sont des commentaires
  pour bash : le même script tourne sur une lane locale et sous Slurm.
- **Les logiciels viennent du registre du labo** : ses lignes sont placées en tête du script, avant `set -u`.
- **Une étape est finie quand `<étape>.gro` existe** : GROMACS n'écrit ce fichier qu'au bout de l'étape. C'est ce qui
  rend le script relançable.
- **Le serveur lit sans GROMACS** ce que mdrun écrit : le pas courant dans le `.log`, les énergies dans le `.edr`
  (lecteur incrémental, vérifié contre `gmx energy`).
- **Un signal d'arrêt** est transmis à mdrun, qui écrit son point de reprise ; seul le script principal rend compte,
  une seule fois.
- **Un build est un job comme un autre** : ses étapes sont reprenables, et il laisse un dossier `system/` d'entrées
  GROMACS avec son protocole et sa recette.

## Configuration

`nanoflipper init` écrit un fichier commenté ; [deploy/config.example.toml](deploy/config.example.toml) est l'exemple
pour nrrf-hpc. L'essentiel :

```toml
[server]
projects_root = "/srv/data/nanoflipper"     # stockage partagé, même chemin sur les machines de calcul
import_roots = ["/srv/data/depots"]

[auth]
mode = "cryoplug"                  # none (localhost seulement) | local (compte de secours) | cryoplug

[quotas]
max_running_per_user = 2
max_launches = 200                 # jobs qu'une simulation peut enchaîner

[registry]
command = "ssh nanoflipper@nrrf-hpc /srv/data/Elsa_AI/infra/claude-science/registre-labo env {machine} {tools}"

[builder]
ambertools = true                                   # active l'éditeur de scène tout-atome (tleap, packmol-memgen, ParmEd)
amber_registry = ["ambertools"]                     # son nom dans le registre du labo
martini_dir = "/srv/data/logiciels/martini/3.0.0"   # active le builder de membranes Martini

[[lanes]]
name = "rfhpc6"
type = "slurm"
ssh = "nanoflipper@rfhpc6"
partition = "gpu"
time_limit = "24:00:00"
registry = ["gromacs"]
```

## Tests

```bash
pytest
```

Les tests utilisent de faux `gmx`, `sbatch`, `squeue`, `scancel`, `sacct`, `sinfo`, `ssh`, `nvidia-smi`, `insane`,
`martinize2`, `tleap` et `packmol-memgen` (`tests/fakes/bin`) et un faux CryoPlug.

Avec les vrais outils dans le `PATH`, d'autres tests font tourner toute la chaîne : simulation, arrêt et reprise,
tranches, prolongation, lecture des énergies comparée à `gmx energy`, builds puis simulations.

```bash
pytest -m gromacs
```

La CI (`.github/workflows/tests.yml`) lance les tests sous Python 3.10, 3.12 et 3.13, les tests avec GROMACS de
conda-forge, insane, martinize2 et les paramètres Martini 3, ceux avec AmberTools, et construit l'image Docker.

## Vérifié, et pas encore vérifié

Vérifié avec les vrais outils, pendant le développement et en CI :

- GROMACS 2026.3 (CPU) : simulations, arrêt et reprise, tranches sous limite de temps, prolongation ;
- insane, martinize2 et les paramètres Martini 3.0.0 : construction de membranes puis simulation ;
- AmberTools 26 (tleap, packmol-memgen, ParmEd) : scènes tout-atome dans l'eau et en membrane (lipides mélangés,
  feuillets différents, cholestérol, pont disulfure, eau TIP3P et OPC), conversion vers GROMACS, puis
  minimisation, les six équilibrations et la production ;
- la recherche de l'orientation d'une protéine dans la membrane, comparée à OPM sur dix protéines : 6° d'écart en
  moyenne, 12° au pire ;
- le serveur MCP, avec le SDK MCP officiel, en HTTP et en stdio ;
- l'interface dans un navigateur ; l'image Docker.

**Pas encore vérifié, faute d'accès au labo** : le vrai Slurm et le SSH (faux exécutables), le registre du labo,
un vrai CryoPlug (faux serveur), `nvidia-smi` et GROMACS sur GPU, de vraies archives CHARMM-GUI (archives
reconstituées). La [mise en service](docs/MISE-EN-SERVICE.md) passe sur chacun de ces points.

## Limites connues

- Dans Docker, pas de lane locale : Slurm seulement.
- Une commande `ssh` qui ne répond pas retarde les actions jusqu'à son délai (10 s à la connexion).
- L'éditeur de scène ne place que des protéines : ligands, sucres, ions liés et cofacteurs d'un fichier sont
  écartés (et listés). Champs de force AMBER seulement : pour CHARMM36, construire dans CHARMM-GUI et importer.
- Les histidines prennent l'état que leur nom donne (HIS devient HIE) : pas de calcul de pKa.
- Là où des résidus manquent, la chaîne est coupée et ses bouts deviennent des extrémités chargées.
- Pas d'analyses de trajectoire (aire par lipide, épaisseur, RMSD) : les courbes viennent du fichier d'énergie.
