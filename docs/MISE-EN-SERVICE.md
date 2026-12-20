# Mise en service sur les serveurs du labo

Ce guide sert à installer nanoflipper sur nrrf-hpc et à vérifier, point par point, ce qui n'a pas pu l'être pendant
le développement : le vrai Slurm, le SSH, le registre du labo, CryoPlug et les GPU. Compter une demi-journée.

Chaque étape dit **ce qu'on attend**. Quand le résultat diffère, noter la sortie exacte : c'est ce qu'il faut pour
corriger.

## 0. Ce qu'il faut avoir

| Quoi | Détail | Fait |
|---|---|---|
| Compte de service | par exemple `nanoflipper`, sur nrrf-hpc, rfhpc6 et rfws, autorisé sur la partition `gpu` | ☐ |
| Clé SSH | une clé sans phrase de passe, acceptée par les trois machines pour ce compte | ☐ |
| Dossier partagé | `/srv/data/nanoflipper`, en écriture pour le compte, **au même chemin** sur les trois machines | ☐ |
| Docker | le compte peut lancer `docker compose` sur nrrf-hpc ; un port libre (39600 par défaut) | ☐ |
| GROMACS au registre | son nom dans le registre, et la commande (`gmx` ou `gmx_mpi`) | ☐ |
| CryoPlug | son adresse sur nrrf-hpc (port, http ou https) | ☐ |
| Pour l'éditeur de scène tout-atome | AmberTools (récent : `packmol-memgen`, `tleap`, et son Python avec ParmEd) au registre | ☐ |
| Pour le builder Martini | insane, martinize2 (vermouth) et les fichiers `.itp` de Martini 3, accessibles aux nœuds | ☐ |

Vérifier le registre, sur nrrf-hpc :

```bash
L=/srv/data/Elsa_AI/infra/claude-science/registre-labo; "$L" cherche gromacs; "$L" env rfhpc6 gromacs
```

Attendu : des lignes de shell (`export`, `source`, `module load`…) qui rendent `gmx` disponible. Ce sont ces lignes que
nanoflipper place en tête de chaque job.

## 1. Installer

Sur nrrf-hpc, avec le compte de service :

```bash
git clone https://github.com/DrQuercus/nanoflipper.git && cd nanoflipper
```

```bash
cp deploy/config.example.toml deploy/config.toml
```

Dans `deploy/config.toml`, renseigner ce qui est marqué « to confirm » : le port, `projects_root`, l'adresse de
CryoPlug (`[auth.cryoplug]`), le nom de GROMACS au registre (`registry = ["gromacs"]`) et, pour chaque lane, le compte
(`ssh = "nanoflipper@rfhpc6"`). Ajouter dans `[server] import_roots` les dossiers où les membres rangent leurs archives.

Déposer la clé du compte de service et les empreintes des machines :

```bash
mkdir -p deploy/ssh && cp ~/.ssh/id_ed25519 deploy/ssh/ && ssh-keyscan nrrf-hpc rfhpc6 rfws > deploy/ssh/known_hosts && chmod 700 deploy/ssh && chmod 600 deploy/ssh/id_ed25519
```

Créer un compte de secours (pour entrer quand CryoPlug est arrêté) et reporter les deux lignes affichées dans
`[auth.rescue]` :

```bash
NANOFLIPPER_UID=$(id -u) NANOFLIPPER_GID=$(id -g) docker compose -f deploy/compose.yaml run --rm nanoflipper rescue-password
```

Démarrer :

```bash
NANOFLIPPER_UID=$(id -u) NANOFLIPPER_GID=$(id -g) docker compose -f deploy/compose.yaml up -d --build
```

## 2. Vérifier les lanes

```bash
docker compose -f deploy/compose.yaml exec nanoflipper nanoflipper check
```

Attendu, pour chaque lane : `[ok]`, la version de Slurm, la partition `gpu`, et la version de GROMACS.

| Si la sortie dit | C'est que |
|---|---|
| `Permission denied (publickey)` | la clé n'est pas acceptée pour ce compte sur cette machine |
| `Host key verification failed` | la machine manque dans `deploy/ssh/known_hosts` |
| `sinfo: command not found` | Slurm n'est pas dans le `PATH` d'une session SSH non interactive : renseigner `slurm_bin` dans la lane |
| `GROMACS (gmx) did not start` avec un registre configuré | normal à ce stade : les lignes du registre ne sont lues qu'au lancement d'un job ; le test 4 tranche |

## 3. Vérifier la connexion

1. Ouvrir CryoPlug dans le navigateur et s'y connecter.
2. Ouvrir `http://nrrf-hpc:39600` **avec le même nom d'hôte** que CryoPlug.

Attendu : nanoflipper s'ouvre sans redemander de mot de passe, le nom apparaît en haut à droite.

| Si | C'est que |
|---|---|
| la page de connexion revient en boucle | le cookie de CryoPlug n'arrive pas : noms d'hôte différents, ou CryoPlug en HTTPS et nanoflipper en HTTP |
| « CryoPlug does not answer » | `[auth.cryoplug] url` ne joint pas CryoPlug depuis le conteneur |

Vérifier aussi qu'un compte non administrateur ne voit pas le bouton « Test » des lanes, ni les projets des autres.

## 4. Première simulation, de bout en bout

Le dépôt fournit une petite bicouche jouet (600 particules, quelques secondes) :

```bash
python3 tests/toy_bilayer.py /srv/data/nanoflipper/essai-bicouche 200000
```

Ajouter `/srv/data/nanoflipper` à `import_roots` si ce n'est pas fait, puis dans l'interface : créer un projet,
« New simulation », ouvrir `essai-bicouche`, choisir la lane **rfhpc6**, 1 GPU, « Create and queue ».

Attendu, dans l'ordre :

| Ce qu'on regarde | Attendu |
|---|---|
| Statut | `queued` → `starting` → `running` en quelques secondes |
| `squeue -u nanoflipper` sur rfhpc6 | un job `nf-<utilisateur>-P1S1` |
| Onglet Log | la ligne `== nanoflipper P1/S1 on rfhpc6`, puis les sorties de grompp et mdrun |
| Étapes | les trois passent à `done` l'une après l'autre |
| Onglet Curves | température, pression, densité, boîte pendant l'étape `step3_npt` |
| Onglet 3D view | la bicouche, vue de côté |
| Fin | statut `completed`, vitesse en ns/jour affichée par étape |

Regarder ensuite le script qui a tourné (onglet Files, `job.sh`) : les lignes du registre doivent y figurer avant
`set -u`, et `job.log` doit montrer que GROMACS a vu le GPU (`1 GPU selected for this run`).

Refaire le même essai sur **rfws** et sur **nrrf-hpc**.

## 5. Arrêt, reprise, tranches

| Essai | Comment | Attendu |
|---|---|---|
| Arrêt | lancer l'essai avec 5 000 000 de pas, cliquer « Stop » pendant `step3_npt` | statut `killed`, l'étape `interrupted`, le job disparaît de `squeue` |
| Reprise | « Continue » | un nouveau job ; les étapes finies sont sautées, la troisième reprend là où elle en était |
| Tranches | même essai avec « Time limit » `0:03` (3 minutes) | plusieurs jobs se suivent d'eux-mêmes (« Launches » augmente), sans intervention |
| Annulation côté Slurm | `scancel <job>` à la main sur la machine | statut `killed`, « Stopped by its lane », et **pas** de relance automatique |
| Prolongation | sur une simulation terminée, « Extend », 1 ns | la dernière étape repart et ses courbes continuent |
| Redémarrage du serveur | `docker compose restart` pendant qu'une simulation tourne | la simulation continue ; au retour, l'interface la retrouve |

## 6. GPU et placement

Page **Resources** : pour chaque machine, les cartes avec leur charge et leur mémoire, et la file Slurm de tout le
monde.

| Si | C'est que |
|---|---|
| pas de cartes affichées pour une machine | `nvidia-smi` n'est pas dans le `PATH` d'une session SSH sur cette machine |
| la file Slurm est vide alors que des jobs tournent | `squeue` répond différemment : noter la sortie de `squeue -h -o '%i\|%u\|%T\|%j\|%b\|%M\|%l\|%P'` |

Lancer ensuite trois simulations avec la lane « Automatic » : elles doivent se répartir sur les machines qui ont de la
place.

**Une machine à GPU sans Slurm** (lane locale, une station de travail) : `nanoflipper init` lit les cartes de la
machine (`nvidia-smi`) et écrit `gpus = [0, …]` dans la lane, qui les donne alors une simulation à la fois. Une lane
avec `gpus = []` ne gère pas les cartes : chaque simulation les voit toutes, quel que soit le nombre de GPU demandé,
et le planificateur ne les compte pas ; « Test », sur la page Resources, et `nanoflipper check` le signalent.

Le test d'une lane dit aussi comment son GROMACS est compilé (`MPI library`, `GPU support`). nanoflipper en tient
compte à chaque lancement : un rang (`-ntmpi 1`) pour un GROMACS thread-MPI dont les options n'en donnent pas
(sinon GROMACS refuse le nombre de threads dès qu'il utilise un GPU) ; avec **OpenCL**, ni forces liées ni
intégration sur le GPU, qu'OpenCL ne sait pas faire (le journal le dit) ; et pas d'intégration sur le GPU pour une
étape que GROMACS refuse d'y intégrer (minimisation, Nose-Hoover). Avec une carte NVIDIA, une compilation **CUDA**
de GROMACS fait aussi ces deux calculs sur le GPU : vérifier `GPU support` dans le test de la lane.

### Mesurer la vitesse sur une carte

C'est le premier essai à faire sur GPU : il dit ce que vos machines donnent réellement. Sur la simulation du point 4,
une fois sa production commencée, « Benchmark » (60 s par réglage, une dizaine de minutes en tout). Attendu : huit
réglages, chacun avec ses ns/jour ; « Everything on the GPU » en tête ou proche ; et la ligne « Most in total » si
plusieurs simulations côte à côte rapportent plus.

| Si | C'est que |
|---|---|
| tous les réglages GPU disent « did not run » | le GROMACS du registre n'est pas compilé pour le GPU, ou le job n'a pas reçu de carte (`gres`) |
| seul un réglage échoue, avec « Update task on the GPU… » | le système ou la version ne permet pas l'intégration sur GPU : les autres réglages restent valables |
| « As it runs now » est loin derrière « Everything on the GPU » | les `mdrun_flags` de la lane laissent du calcul sur le CPU : y mettre le réglage gagnant |

Noter les chiffres : ils remplacent les estimations. Le réglage gagnant peut aller dans `mdrun_flags` de la lane (pour
tout le monde) ou rester propre à une simulation (« Use »).

### Partager une carte entre plusieurs simulations (facultatif)

À faire seulement si le benchmark montre un gain net à deux ou quatre simulations côte à côte, ce qui est attendu
pour les petits systèmes sur une A40. C'est un réglage de Slurm, donc l'affaire de Rémi :

- Slurm sait découper une carte en parts (**sharding**, `shard` dans `GresTypes` et `gres.conf`) ou la partager par
  **MPS** (`mps`), qui mélange mieux les calculs : à régler d'après la documentation de votre version de Slurm, je
  n'ai pas pu l'essayer ;
- puis, dans `deploy/config.toml`, une lane de plus sur la même machine, qui demande une part de carte :

```toml
[[lanes]]
name = "rfhpc6-partage"
type = "slurm"
ssh = "nanoflipper@rfhpc6"
partition = "gpu"
gres = "shard"            # ou "mps:50" : la moitié d'une carte par job
max_jobs = 8
cpus = 4                  # moins de threads par job : ils sont plusieurs sur la machine
time_limit = "24:00:00"
registry = ["gromacs"]
mdrun_flags = "-ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu -pin off"   # le réglage gagnant du benchmark, sans épinglage des threads
```

Les réplicas se lancent alors sur cette lane. Vérifier avec `nvidia-smi` que plusieurs `gmx` occupent la même carte,
et comparer le total des ns/jour à ce que le benchmark annonçait. Sans réglage de Slurm, ne rien changer : une lane
qui demande `gpu` garde une carte par job. (Sur une lane locale, `gpu_share = 2` fait la même chose sans Slurm.)

## 7. Une vraie archive CHARMM-GUI

« New simulation », « Upload an archive… », déposer une archive Membrane Builder, puis une archive Martini Maker.

Attendu : l'archive est décompactée dans le projet, le dossier `gromacs/` est ouvert, la structure, la topologie,
l'index et les étapes sont reconnus, et le `-maxwarn` du README est repris.

C'est le point le moins vérifié : la reconnaissance a été écrite d'après le format connu des archives, sans archive
réelle sous la main. Si une archive n'est pas reconnue, noter la liste des fichiers de son dossier `gromacs/`.

Lancer la simulation en réduisant la production à 1 ns pour l'essai.

## 8. Le builder

**Protéine dans l'eau** (GROMACS seul) : « Build a system », déposer un PDB, « Build ». Attendu : six étapes, puis
« New simulation from this system ».

**Pas de 4 fs et octaèdre** : refaire le build de la protéine dans l'eau avec « Time step of the production » à 4,
puis sa simulation : la production doit tourner presque deux fois plus vite, à la même température. Pour une scène
sans membrane, « Shape of the box : octahedron » doit donner environ un quart d'atomes en moins.

**Scène tout-atome** : il faut AmberTools sur les machines. Le trouver au registre, puis vérifier, dans un job, que ses
outils répondent (les trois premiers pour toute scène, les trois derniers pour les petites molécules) :

```bash
L=/srv/data/Elsa_AI/infra/claude-science/registre-labo; "$L" cherche ambertools; "$L" env rfhpc6 ambertools
```

```bash
packmol-memgen --available_lipids | head -3; tleap -h | head -2; python3 -c "import parmed; print(parmed.__version__)"
```

```bash
antechamber -h | head -3; parmchk2 -h | head -3; command -v sqm
```

Renseigner `[builder]` dans `deploy/config.toml` (`ambertools = true`, `amber_registry`, et `amber_python` si le Python
d'AmberTools ne s'appelle pas `python3` : `amber.python` pour une installation compilée), redémarrer.

Versions : AmberTools 25 et 26 conviennent. Le nombre de threads n'est donné à packmol-memgen que s'il connaît
l'option `--cpus` (versions de 2026) : le build le demande à l'outil (`packmol-memgen --help`, gardé dans
`work/packmol-memgen.help`). Les 257 lipides proposés existent avec les mêmes charges et aires dans les tables de
2025 et de 2026, Lipid_ext compris. Si un outil refuse une option, la page du build le dit avec son nom : donner alors
la version installée (premières lignes du journal).

Deux réglages décident de ce que l'éditeur propose comme lipides. `amber_lipid_ext = true` (par défaut) ajoute les
quatre stérols de Lipid_ext (ergostérol, sitostérol, stigmastérol, campestérol) : leurs paramètres sont une extension
bêta livrée dans le paquet Python de PACKMOL-Memgen, d'où l'importance de `amber_python` ; ils sont marqués
expérimentaux dans l'éditeur, et `false` les retire. `amber_lipids` restreint la liste (vide : les 257 lipides de la
table de PACKMOL-Memgen). `packmol_memgen_options` est ajouté en dernier à la commande : ce qu'on y met l'emporte sur
l'effort d'empaquetage demandé dans une recette.

Puis, dans « Build a system », ouvrir l'éditeur :

1. une **bicouche POPC seule** de 6 × 6 nm : attendu, quatre étapes, une dizaine de minutes ;
2. une **protéine membranaire d'OPM** (code `1py6`, par exemple) avec la bicouche par défaut : elle arrive dans la
   membrane ; attendu, cinq étapes ;
3. la même **dans l'eau seule** (décocher la membrane) : attendu, trois étapes, moins d'une minute ;
4. une **protéine avec une petite molécule** (un SDF ou un MOL2 avec ses hydrogènes), dans l'eau : attendu, une étape
   `ligands` de plus en tête, qui passe en moins de quelques minutes ;
5. sur une protéine, **« States by pKa »** à pH 7 : la liste des résidus renommés s'affiche (PROPKA tourne dans le
   serveur lui-même, il est installé avec nanoflipper : rien à trouver au registre).

Lancer la simulation du deuxième système en réduisant la production : les six équilibrations doivent passer, et la
boîte se resserrer vers la taille annoncée.

| Si | C'est que |
|---|---|
| « All-atom scene » est grisé | `ambertools = true` manque dans `[builder]` |
| l'éditeur dit qu'il lui faut three.js | le serveur n'a pas pu le télécharger au démarrage (pas d'Internet : son journal le dit) : lancer `nanoflipper fetch-viewer` (l'image Docker le fait à sa construction) |
| « Add » avec un code PDB ou OPM échoue | le serveur n'a pas accès à Internet : déposer le fichier, ou mettre `fetch = false` pour retirer la tentative |
| l'étape `membrane` échoue tout de suite | `packmol-memgen` ou `packmol` n'est pas dans le `PATH` du job : voir `amber_registry` ou `amber_setup` |
| « Packmol path defined but not found on » dans le journal (versions avant le 19/12/2026) | packmol-memgen ne cherche `packmol` que dans `$AMBERHOME/bin`, et `AMBERHOME` n'était pas défini : nanoflipper lui donne maintenant le `packmol` du `PATH` (ou `[builder] packmol`) |
| « When using GPUs, setting the number of OpenMP threads without specifying the number of ranks » (versions avant le 20/12/2026) | une lane sans `mdrun_flags` sur une machine à GPU : nanoflipper donne maintenant un rang (`-ntmpi 1`) à un GROMACS thread-MPI quand les options n'en donnent pas |
| « Update task can not run on the GPU » ou « Bonded interactions on the GPU were required » | un réglage « tout sur le GPU » avec un GROMACS OpenCL, ou une étape qu'il ne sait pas intégrer sur le GPU (minimisation, Nose-Hoover) : nanoflipper retire maintenant ces options là où GROMACS les refuse, et le dit dans le journal |
| « packmol-memgen: error: unrecognized arguments » | une version de packmol-memgen qui ne connaît pas une option : la page du build la nomme ; donner la version (premières lignes du journal) |
| l'étape `convert` échoue sur `import parmed` | `amber_python` ne désigne pas le Python d'AmberTools |
| l'étape `topology` dit « tleap wrote no topology » | tleap refuse un résidu ou un atome : son message est dans le journal |
| l'étape `ligands` échoue tout de suite | `antechamber`, `sqm` ou `parmchk2` n'est pas dans le `PATH` du job (ils font partie d'AmberTools) |
| l'étape `ligands` dit « antechamber gave no parameters » | la charge nette donnée n'est pas celle de la molécule, ou il lui manque des hydrogènes |

**Membrane Martini** : renseigner d'abord `[builder]` dans `deploy/config.toml` (`martini_dir`, et `registry` ou
`setup` pour rendre `insane` et `martinize2` disponibles), redémarrer, puis construire une bicouche POPC seule, et une
membrane avec protéine.

| Si | C'est que |
|---|---|
| « Martini 3 membrane » est grisé | `martini_dir` n'est pas renseigné |
| l'étape `protein` échoue sur `-dssp` | martinize2 ne trouve pas de quoi calculer la structure secondaire : adapter `martinize2_options` |
| l'étape `topology` échoue sur `cp` | les quatre fichiers `martini_v3.0.0*.itp` ne sont pas dans `martini_dir` |

## 9. Analyses, réplicas, notifications

**Analyse** : sur la simulation du point 4 (ou celle d'une scène membranaire), « Analyse ». Attendu : un job sans GPU
de quelques minutes, puis l'onglet **Results** avec ses courbes (RMSD, fluctuations et rayon de giration s'il y a une
protéine ; densité, épaisseur et aire par lipide s'il y a une bicouche) et l'onglet **Film** qui rejoue la trajectoire.

**Réplicas** : sur la même simulation, « Replicas », deux copies, lancées. Attendu : deux nouvelles simulations
« · replica 2 » et « · replica 3 » qui refont toutes les étapes ; leurs courbes de température suivent la même
moyenne sans se superposer point par point. Une fois terminées, onglet **Replicas** de l'une d'elles, « Analyse them
all » : attendu, le tableau se remplit, avec en pied la moyenne entre réplicas ± l'erreur standard, et les courbes des
trois superposées. « SVG » sur une courbe enregistre la figure ; « Export » sur la page du projet le télécharge en zip.

**Notifications** (facultatif) : créer un webhook entrant dans la messagerie du labo, puis dans `deploy/config.toml` :

```toml
[notify]
webhook_url = "https://…"                # l'adresse donnée par la messagerie : un secret, à ne pas commiter
events = ["completed", "failed", "stopped"]
min_minutes = 10                         # ne pas annoncer les jobs terminés en moins de dix minutes
```

Redémarrer, puis envoyer un message d'essai :

```bash
docker compose -f deploy/compose.yaml run --rm nanoflipper notify-test
```

Attendu : « Message sent », et la ligne dans le salon. Le serveur doit pouvoir joindre la messagerie ; l'adresse du
webhook n'est jamais écrite dans les journaux, seulement son hôte.

## 10. Elsa

Créer un jeton d'API dans CryoPlug, puis brancher Elsa sur `http://nrrf-hpc:39600/mcp` avec ce jeton (la page
**AI agents** donne la commande). Lui demander :

> Regarde l'état de nanoflipper, puis dis-moi où en est la simulation P1/S1 et si elle se comporte bien.

Attendu : elle appelle `server_status`, lit la skill, puis `get_simulation` et `get_energies`, et rapporte des nombres
qui sont ceux de l'interface. Vérifier dans **Resources › Recent activity** que ses actions sont tracées avec
« token » dans la colonne *Through*.

## Ce qui n'a pas été vérifié avant cette mise en service

| Point | État |
|---|---|
| Vrai Slurm (`sbatch`, `squeue`, `sacct`, `scancel`) | testé avec de faux exécutables qui les imitent |
| SSH vers les machines | testé avec un faux `ssh` |
| Registre du labo | jamais appelé |
| CryoPlug | testé contre un faux serveur qui répond comme son `/api/me` |
| GROMACS sur GPU | testé sur CPU seulement ; les options de mdrun suivent ce que GROMACS 2026 accepte sur GPU d'après ses sources (rangs thread-MPI, OpenCL, intégration), reproduit par le faux `gmx` des tests |
| `nvidia-smi` | testé avec un faux |
| Archives CHARMM-GUI réelles | testé sur des archives reconstituées |
| AmberTools du registre | testé avec AmberTools 26 et AmberTools 25.3 de conda-forge (packmol-memgen 2026.3.25 et 2025.6.30) ; la 2025.1.29 du labo refusait `--cpus`, qui n'est plus passé qu'aux versions qui le connaissent |
| Téléchargement PDB | testé avec OPM seulement (la PDB n'était pas joignable depuis l'environnement de développement) |
| Webhook de messagerie | testé contre un faux serveur HTTP : le format `{"text": …}` est celui de Mattermost, Slack et Rocket.Chat |
| Benchmark sur GPU | les réglages GPU n'ont tourné qu'avec un faux `gmx` ; sur CPU, vérifié avec le vrai |
| Partage d'une carte (shard, MPS) | la demande Slurm est écrite et testée, jamais soumise à un vrai Slurm |
| Pas de 4 fs | vérifié sur CPU, runs de 300 ps au plus : à comparer à 2 fs sur vos systèmes et vos durées |

Vérifié avec les vrais outils pendant le développement : GROMACS 2026.3 (CPU), insane, martinize2 et les paramètres
Martini 3.0.0, AmberTools 26 et 25 (tleap, packmol-memgen, antechamber, sqm, parmchk2, ParmEd), de la construction d'un
système à la fin de sa simulation, puis son analyse et ses réplicas ; PROPKA 3.5 ; l'éditeur de scène et les pages de
simulation dans un navigateur.
