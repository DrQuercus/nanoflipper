# nanoflipper

Dynamique moléculaire dans le navigateur, sur les machines Slurm du labo : construire un système, lancer et suivre
des simulations GROMACS, voir les machines et leurs GPU, et piloter le tout depuis une IA par MCP.

Version **1.0.0rc6** : tout est développé et testé hors du labo ; elle devient 1.0.0 une fois validée sur les
serveurs avec la [check-list de mise en service](docs/MISE-EN-SERVICE.md).

- [Guide d'utilisation](docs/GUIDE.md)
- [Mise en service sur les serveurs, avec la check-list de test](docs/MISE-EN-SERVICE.md)
- [Plan d'origine et choix de conception](docs/PLAN.md)

## Ce que fait nanoflipper

| | |
|---|---|
| **Construire** | Un **éditeur de scène 3D** tout-atome : on ajoute des protéines (fichier PDB, code PDB ou OPM) et des petites molécules (SDF, MOL2, PDB), on les déplace et on les tourne à la souris, la bicouche et la boîte d'eau suivent ; AmberTools construit la scène telle qu'elle est dessinée (ff14SB ou ff19SB, Lipid21, GAFF2 avec charges AM1-BCC pour les ligands), convertie pour GROMACS avec son protocole d'équilibration. États de protonation par pKa (PROPKA), coiffes ACE/NME aux coupures de chaîne. Et deux assistants : protéine soluble (GROMACS seul), membrane Martini 3 (insane, martinize2). L'éditeur guide en **six étapes**, chaque réglage porte sa description, et le serveur relit la recette avant le build (ce que la science déconseille est montré avant de lancer). **257 lipides** tout-atome avec recherche (Lipid21, plus quatre stérols expérimentaux dont l'ergostérol), et des **membranes connues** prêtes à poser — *E. coli*, *B. subtilis*, érythrocyte humain — chacune avec la composition mesurée, sa référence et ce que le modèle laisse de côté. |
| **Importer** | Une archive CHARMM-GUI déposée dans le navigateur, ou un dossier du serveur : structure, topologie, index et étapes sont reconnus. |
| **Lancer** | Une lane par machine, par `ssh` puis `sbatch`, avec les logiciels du registre du labo. Placement automatique sur la machine qui a de la place, quota par personne. |
| **Durer** | Les longues simulations se découpent en jobs sous la limite de temps et s'enchaînent seules. Arrêt propre, reprise au point de contrôle, prolongation. |
| **Suivre** | Avancement, ns/jour, temps restant ; courbes de température, pression, énergie, densité, boîte ; journal. Une **vue 3D** avec un panneau par sorte de molécule : rubans, bâtons, sphères, surfaces, billes Martini à leur taille ; couleurs par hydrophobicité (Wimley–White), charge des résidus, charges partielles du champ de force, type de bille Martini, avec leur légende ; le **film** de chaque étape et un mode **direct** qui ajoute une image à chaque point de reprise ; image PNG. |
| **Analyser** | Un bouton lance l'analyse d'une trajectoire comme un job : RMSD (protéine, ligands), fluctuation par résidu, rayon de giration, densité à travers la bicouche et son épaisseur, aire par lipide, et un **film** de la trajectoire lu dans le navigateur. |
| **Répéter** | Des **réplicas** d'une simulation en un clic : mêmes entrées, vitesses de départ tirées indépendamment (les graines fixées dans les `.mdp` sont libérées). Un onglet les **compare** : courbes superposées, moyenne et erreur standard de chaque grandeur entre réplicas. |
| **Aller plus vite** | Un **benchmark** mesure sur la machine les réglages de `mdrun` (ce qui va sur le GPU, threads, plusieurs simulations par carte) et garde le meilleur. Un **pas de 4 fs** (masses des hydrogènes réparties) double presque le temps simulé par jour. Une boîte en **octaèdre tronqué** enlève un quart de l'eau des systèmes solubles. Les lanes peuvent **partager une carte** entre plusieurs jobs. |
| **Exporter** | Chaque courbe en figure SVG ou en CSV ; les résultats d'une simulation, ou un **projet entier** (entrées, recettes, scripts, journaux, énergies, analyses, avec sa description), en un zip. |
| **Prévenir** | Un webhook (Mattermost, Slack, Rocket.Chat…) reçoit un message quand un job se termine, échoue ou est arrêté par sa machine. |
| **Machines** | Les cartes graphiques de chaque machine (charge, mémoire, qui s'en sert) et sa file Slurm. |
| **Comptes** | Ceux de CryoPlug : rien à créer, pas de mot de passe propre. Projets partagés entre membres. |
| **IA** | Un serveur MCP de 29 outils et une skill : un agent regarde, construit, lance, suit, analyse, répète, compare, mesure la vitesse, arrête et prolonge, avec les droits de la personne. Il ne supprime rien et n'exécute aucune commande. |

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

`init` écrit `~/.nanoflipper/config.toml` (la lane locale y reçoit les cartes graphiques que `nvidia-smi` voit). Y
indiquer dans `[server] import_roots` les dossiers d'où l'on peut importer. Au premier démarrage, le serveur
télécharge lui-même Mol* et three.js (le visualiseur et l'éditeur de scène) depuis le registre npm ; sur une machine
sans accès à Internet, les installer d'abord depuis une machine qui en a :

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
- **Une analyse aussi** : elle lit la trajectoire de la simulation avec les outils de GROMACS (`gmx rms`, `rmsf`,
  `gyrate`, `density`) et laisse ses courbes et son film dans son propre dossier `results/`.
- **Un réplica repart des entrées**, pas des résultats : chaque simulation garde la liste de ce qu'elle a reçu.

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
ambertools = true                                   # active l'éditeur de scène tout-atome (tleap, packmol-memgen, antechamber, ParmEd)
amber_registry = ["ambertools"]                     # son nom dans le registre du labo
martini_dir = "/srv/data/logiciels/martini/3.0.0"   # active le builder de membranes Martini

[notify]
webhook_url = "https://chat.labo.example/hooks/…"   # prévenu quand un job se termine, échoue ou est arrêté

[[lanes]]
name = "rfhpc6"
type = "slurm"
ssh = "nanoflipper@rfhpc6"
partition = "gpu"
time_limit = "24:00:00"
registry = ["gromacs"]
```

`nanoflipper notify-test` envoie un message d'essai au webhook.

## Tests

```bash
pytest
```

Les tests utilisent de faux `gmx`, `sbatch`, `squeue`, `scancel`, `sacct`, `sinfo`, `ssh`, `nvidia-smi`, `insane`,
`martinize2`, `tleap`, `packmol-memgen`, `antechamber` et `parmchk2` (`tests/fakes/bin`), un faux CryoPlug et un faux
webhook. Avec Playwright et les bibliothèques 3D installées (`nanoflipper fetch-viewer`), d'autres tests pilotent
l'interface dans un vrai navigateur.

Avec les vrais outils dans le `PATH`, d'autres tests font tourner toute la chaîne : simulation, arrêt et reprise,
tranches, prolongation, lecture des énergies comparée à `gmx energy`, builds puis simulations, analyses.

```bash
pytest -m gromacs
```

La CI (`.github/workflows/tests.yml`) lance les tests sous Python 3.10, 3.12 et 3.13, les tests avec GROMACS de
conda-forge, insane, martinize2 et les paramètres Martini 3, ceux avec AmberTools, ceux de l'interface dans
Chromium, et construit l'image Docker.

## Vérifié, et pas encore vérifié

Vérifié avec les vrais outils, pendant le développement et en CI :

- GROMACS 2026.3 (CPU) : simulations, arrêt et reprise, tranches sous limite de temps, prolongation ;
- insane, martinize2 et les paramètres Martini 3.0.0 : construction de membranes puis simulation ;
- AmberTools 26 et 25 (tleap, packmol-memgen, ParmEd) : scènes tout-atome dans l'eau et en membrane (lipides mélangés,
  feuillets différents, cholestérol, pont disulfure, eau TIP3P et OPC), conversion vers GROMACS, puis
  minimisation, les six équilibrations et la production ;
- antechamber, sqm et parmchk2 : petites molécules en GAFF2 avec charges AM1-BCC, libres ou attachées à leur
  protéine, dans l'eau et en membrane, jusqu'à la production ;
- PROPKA 3.5 : états de protonation à un pH donné ; coiffes ACE et NME aux coupures (OmpA, six coiffes) ;
- les analyses avec les outils de GROMACS sur une vraie trajectoire (rhodopsine en membrane) : RMSD, RMSF, rayon de
  giration, densité, épaisseur, aire par lipide, film ;
- les réplicas : entrées recopiées, graines libérées, simulations indépendantes menées à leur terme, puis comparées
  (trois réplicas d'une protéine avec ses ligands : RMSD, rayon de giration, moyenne et erreur standard) ;
- le benchmark, sur CPU : cinq réglages mesurés sur un système de 30 000 atomes, arrêt et reprise en cours de mesure ;
- le pas de 4 fs : villine dans l'eau, 68 ns/jour contre 33 à 2 fs, température (302,9 K pour 303,15) et densité
  inchangées sur 300 ps ; même chose par la voie `pdb2gmx` ; une bicouche POPC/CHL1/POPE/POPG menée au bout à 4 fs ;
- l'octaèdre tronqué : 15 695 atomes contre 21 070 pour la même distance entre images, boîte équilibrée à 5,92 nm
  pour 5,93 annoncés, puis simulation et analyse ;
- la recherche de l'orientation d'une protéine dans la membrane, comparée à OPM sur dix protéines : 6° d'écart en
  moyenne, 12° au pire ;
- le serveur MCP, avec le SDK MCP officiel, en HTTP et en stdio ;
- l'interface dans un navigateur ; l'image Docker.

**Pas encore vérifié, faute d'accès au labo** : le vrai Slurm et le SSH (faux exécutables), le registre du labo,
un vrai CryoPlug (faux serveur), `nvidia-smi` et GROMACS sur GPU, de vraies archives CHARMM-GUI (archives
reconstituées), un vrai webhook de messagerie (faux serveur HTTP). Les réglages GPU du benchmark et le partage d'une
carte entre jobs n'ont tourné qu'avec les faux exécutables : leurs gains sont à mesurer sur vos A40. La [mise en service](docs/MISE-EN-SERVICE.md) passe sur chacun de ces points.

## Limites connues

- Dans Docker, pas de lane locale : Slurm seulement.
- Sur une lane locale qui lance plusieurs jobs à la fois, rien ne répartit les cœurs (Slurm le fait sur les
  machines du labo) : garder `max_jobs` × threads sous le nombre de cœurs, sinon les mdrun se ralentissent beaucoup.
- Une commande `ssh` qui ne répond pas retarde les actions jusqu'à son délai (10 s à la connexion).
- L'éditeur de scène place des protéines et des petites molécules organiques. Une petite molécule doit venir avec
  tous ses hydrogènes et au plus 250 atomes (H, C, N, O, F, P, S, Cl, Br, I). Sucres liés, ions métalliques,
  cofacteurs à métal, ligands covalents et acides nucléiques ne sont pas pris en charge : ce qu'un fichier PDB
  contient d'autre que la protéine est écarté, et listé.
- Champs de force AMBER seulement : pour CHARMM36, construire dans CHARMM-GUI et importer.
- Les états de protonation par pKa sont une estimation empirique (PROPKA), demandée à la main ; sans elle, les
  histidines prennent l'état que leur nom donne (HIS devient HIE).
- Les résidus manquants ne sont pas reconstruits : la chaîne est coupée, et ses bouts sont chargés ou coiffés.
- Le pas de 4 fs n'a été validé ici que sur des runs courts (300 ps au plus, 12 000 à 30 000 atomes) : le comparer à
  2 fs sur vos systèmes avant de s'y fier. En membrane, il fait accepter à la production un avertissement de GROMACS
  sur les doubles liaisons des lipides ; pour un travail fin sur les lipides eux-mêmes, garder 2 fs. Il ralentit
  légèrement les mouvements (cinétique, diffusion) sans changer les propriétés d'équilibre.
- L'octaèdre tronqué ne sert qu'aux scènes sans membrane ; la boîte d'une membrane reste rectangulaire.
- L'aire par lipide est celle de la boîte divisée par les phospholipides d'un feuillet : une protéine ou du
  cholestérol dans la bicouche sont comptés avec eux.
- Les analyses sont celles de la liste : pas de sélection libre ni de contacts, liaisons hydrogène ou PMF.
