# nanoflipper

Application web de dynamique moléculaire pour le labo : construire des systèmes (à terme, un builder dans l'esprit de
CHARMM-GUI avec visualisation en direct), lancer et suivre des simulations GROMACS sur les machines Slurm, gérer
machines et GPU, avec des comptes utilisateurs et un serveur MCP pour un pilotage par IA (Elsa).

Le cadrage complet est dans le [plan d'attaque](docs/PLAN.md). **La phase 0 (le socle) est faite** ; le builder,
l'import d'archives, les courbes et le MCP viennent aux phases suivantes.

## Ce que fait la phase 0

- **Projets** avec propriétaire et membres ; chaque projet est un dossier sur le stockage partagé.
- **Simulations** créées depuis un dossier d'entrées GROMACS (par exemple le dossier `gromacs/` d'une archive
  CHARMM-GUI) : structure de départ, topologie, index et étapes (`.mdp`, triés dans l'ordre naturel) sont détectés,
  puis enchaînés, chaque étape partant de la structure écrite par la précédente.
- **Lanes** : là où tournent les simulations. Une lane locale (sur le serveur) ou une lane Slurm par machine, jointe
  par `ssh` puis `sbatch`. File d'attente, nombre de jobs par lane, quota par personne, GPU d'une lane locale.
- **Suivi** : état de chaque étape, journal du job, fichiers du dossier, structure en 3D (Mol\*).
- **Arrêt et reprise** : un arrêt laisse un point de reprise ; « Continue » saute les étapes finies et reprend
  l'étape interrompue (`mdrun -cpi`). Pareil quand Slurm coupe le job à sa limite de temps.
- **Comptes délégués à CryoPlug** (cookie de session ou jeton d'API CryoPlug), plus un compte de secours local.
- Rien n'est jamais supprimé du disque : retirer un projet ou une simulation les sort de nanoflipper, leur dossier
  reste.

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

`init` écrit `~/.nanoflipper/config.toml`. Indiquer dans `[server] import_roots` les dossiers d'où l'on a le droit
d'importer des entrées (les dossiers de ses propres projets sont toujours permis), puis :

```bash
nanoflipper fetch-viewer
```

```bash
nanoflipper check
```

```bash
nanoflipper start
```

L'interface est sur <http://127.0.0.1:39600>. La lane locale demande `gmx` dans le `PATH`.

Sans GROMACS sous la main, les faux exécutables des tests suffisent pour parcourir l'interface :

```bash
PATH="$PWD/tests/fakes/bin:$PATH" nanoflipper start
```

Et pour un jeu d'entrées qui tourne en quelques secondes avec un vrai GROMACS (une petite bicouche « jouet », sans
champ de force à télécharger) :

```bash
python tests/toy_bilayer.py ~/nanoflipper_inputs/toy-bilayer 50000
```

## Comment ça marche

```
navigateur ──► serveur nanoflipper (FastAPI, SQLite) ──► lane ──► job.sh ──► gmx grompp / mdrun
                     ▲                                               │
                     └──────────── events.tsv, job.log ◄─────────────┘   (dossier de la simulation)
```

- **Le job est un script bash** (`job.sh`) écrit par le serveur dans le dossier de la simulation, à chaque lancement.
  Les lignes `#SBATCH` sont des commentaires pour bash : le même script tourne sur une lane locale et sous Slurm.
  **Rien n'est installé sur les machines de calcul.**
- **Le job rend compte par des fichiers** : une ligne par événement dans `events.tsv`, la sortie de GROMACS dans
  `job.log`. Le serveur ne fait que lire ; un redémarrage du serveur ne touche pas aux jobs, il les retrouve.
- **Les logiciels viennent du registre du labo** : au lancement, le serveur demande les lignes
  `registre-labo env <machine> gromacs` et les place en tête du script (avant `set -u`, comme le veut le registre).
- **Slurm** : une commande `squeue` par lane et par tour pour tous les jobs, `sacct` pour la raison d'une fin
  anormale, `scancel` pour l'arrêt. `--time` est toujours renseigné.
- **Une étape est finie quand `<étape>.gro` existe** : GROMACS n'écrit ce fichier que lorsque l'étape va au bout.
  C'est ce qui rend le script relançable tel quel.
- **Un signal d'arrêt** (bouton Stop, `scancel`, limite de temps) est transmis à `mdrun`, qui s'arrête à son pas
  suivant et écrit son point de reprise ; le script attend la fin réelle de `mdrun` avant de rendre compte.

Dans le dossier d'une simulation (`<projects_root>/P1/S1/`) : les entrées copiées, `job.sh`, `events.tsv`,
`job.log`, `submit.log` (réponse de `sbatch`), et les sorties de GROMACS (`<étape>.tpr`, `.log`, `.edr`, `.xtc`,
`.cpt`, `.gro`).

## Configuration

`nanoflipper init` écrit un fichier commenté. L'essentiel :

```toml
[server]
host = "127.0.0.1"                 # "0.0.0.0" demande [auth] mode cryoplug ou local
projects_root = "/srv/data/nanoflipper"     # stockage partagé, même chemin sur les machines de calcul
import_roots = ["/srv/data/depots"]

[auth]
mode = "cryoplug"                  # none (localhost seulement) | local (compte de secours) | cryoplug

[auth.cryoplug]
url = "http://127.0.0.1:39500"     # CryoPlug vu du serveur
login_url = "http://nrrf-hpc:39500/"   # CryoPlug vu des navigateurs : même nom d'hôte que nanoflipper

[quotas]
max_running_per_user = 2

[registry]
command = "ssh nanoflipper@nrrf-hpc /srv/data/Elsa_AI/infra/claude-science/registre-labo env {machine} {tools}"

[[lanes]]
name = "rfhpc6"
type = "slurm"
ssh = "nanoflipper@rfhpc6"
partition = "gpu"
time_limit = "24:00:00"
registry = ["gromacs"]
mdrun_flags = "-ntmpi 1"
```

Comptes : nanoflipper ne stocke aucun mot de passe d'utilisateur. Il demande à CryoPlug (`/api/me`) qui est la
personne, avec le cookie de session CryoPlug du navigateur ou un jeton d'API CryoPlug (`Authorization: Bearer`).
Les administrateurs de CryoPlug administrent nanoflipper, plus les comptes listés dans `[auth] admins`. Un jeton
d'API ne peut rien retirer et ne touche pas aux lanes. Le compte de secours (`nanoflipper rescue-password`) sert
quand CryoPlug est arrêté.

## Déploiement sur nrrf-hpc (Docker)

L'image ne contient que le serveur et un client SSH : pas de GROMACS, les simulations passent par Slurm avec les
logiciels du registre. Préalables, à voir avec Rémi ([plan, §12](docs/PLAN.md)) : le compte de service et sa clé SSH
sur les trois machines, le dossier partagé, Docker et un port sur nrrf-hpc.

```bash
cp deploy/config.example.toml deploy/config.toml
```

Adapter `deploy/config.toml`, puis déposer dans `deploy/ssh/` la clé privée du compte de service et un
`known_hosts` des trois machines (dossier en 700, clé en 600, appartenant au compte). Ces deux chemins sont ignorés
par git.

```bash
NANOFLIPPER_UID=$(id -u nanoflipper) NANOFLIPPER_GID=$(id -g nanoflipper) docker compose -f deploy/compose.yaml up -d --build
```

```bash
docker compose -f deploy/compose.yaml exec nanoflipper nanoflipper check
```

`check` teste chaque lane : Slurm joignable, partitions, GROMACS qui démarre. Le conteneur est en réseau hôte
(CryoPlug sur `localhost`, les machines par leur nom) et monte le stockage partagé **au même chemin** que sur les
machines de calcul, parce que les scripts portent des chemins absolus.

Si CryoPlug est servi en HTTPS, son cookie n'est envoyé qu'en HTTPS : nanoflipper doit alors être servi en HTTPS
sous le même nom d'hôte (reverse proxy).

## Tests

```bash
pytest
```

Les tests utilisent de faux `gmx`, `sbatch`, `squeue`, `scancel`, `sacct`, `sinfo` et `ssh` (`tests/fakes/bin`) et un
faux CryoPlug : ils couvrent le script de job, les lanes, le planificateur, l'authentification et l'API.

Avec un vrai GROMACS dans le `PATH` (par exemple `micromamba create -n gromacs -c conda-forge "gromacs=*=nompi*"`),
trois tests de plus font tourner toute la chaîne sur une petite bicouche jouet : minimisation, NVT, NPT
semi-isotrope, arrêt en cours d'étape puis reprise depuis le point de contrôle, erreur de `grompp`.

```bash
pytest -m gromacs
```

La CI (`.github/workflows/tests.yml`) lance les tests sous Python 3.10, 3.12 et 3.13, les tests avec le vrai GROMACS
de conda-forge, et construit l'image Docker.

## Vérifié, et pas encore vérifié

Vérifié dans l'environnement de développement :

- la chaîne complète avec **GROMACS 2026.3** (conda-forge, CPU) sur une lane locale, arrêt et reprise compris ;
- l'interface dans un navigateur (Chromium) : création de projet, import d'un dossier, suivi, arrêt, reprise, vue 3D ;
- l'image Docker : construction, démarrage, écriture sur le volume avec l'utilisateur du compte de service ;
- la CI sur GitHub Actions : les trois versions de Python, le vrai GROMACS et l'image Docker.

**Pas encore vérifié, faute d'accès au labo** : le vrai Slurm et le vrai SSH (testés avec des faux exécutables qui
imitent `sbatch --parsable`, `squeue`, `sacct`, `scancel`), le registre du labo, un vrai CryoPlug (testé contre un
faux serveur qui répond comme son `/api/me`), GROMACS sur GPU. C'est l'objet de la mise en service sur nrrf-hpc.

## Limites connues de la phase 0

- Dans Docker, pas de lane locale : un job lancé par le conteneur s'arrêterait avec lui. Slurm seulement.
- Une commande `ssh` qui ne répond pas retarde les actions de l'interface jusqu'à son délai (10 s à la connexion).
- La vue 3D montre les systèmes gros grain comme des billes sans liaisons ; les représentations adaptées aux
  membranes viennent avec le suivi (phase 2).
- Pas encore d'import direct d'une archive `.tgz`, de courbes, ni de serveur MCP.
