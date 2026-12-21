# nanoflipper — plan d'attaque

> Application web de dynamique moléculaire : un **builder** de systèmes (dans l'esprit de CHARMM-GUI) avec un visualiseur
> en direct, un **gestionnaire de simulations** GROMACS avec suivi et visualisation en cours de calcul, la **gestion des
> machines et des GPU** du labo, des **comptes utilisateurs**, et un **serveur MCP** pour piloter le tout depuis une IA
> externe (Elsa en premier).
>
> Statut : plan d'origine (version 2 du 18/12/2026), conservé pour ses choix de conception. **Les phases 0 à 5
> sont réalisées dans la version 1.0.0rc6, la phase 6 aussi et l'essentiel de la phase 7** : l'état est en §11, l'usage dans le [guide](GUIDE.md), la validation sur
> les serveurs dans la [mise en service](MISE-EN-SERVICE.md).
---

## 1. Avis général

**Le projet a du sens.** Le besoin est réel : monter un système membranaire propre prend du temps, CHARMM-GUI est
excellent mais déconnecté de vos machines, et suivre des runs GROMACS sur plusieurs serveurs se fait à la main (`ssh`,
`tail`, `gmx energy`…). Une seule interface qui va de la structure aux courbes, et qu'Elsa peut piloter, fera gagner
beaucoup de temps.

**Et il ne part pas de zéro.** CryoPlug a déjà résolu, et éprouvé au labo, la moitié du problème : comptes, sessions et
jetons personnels, serveur MCP (stdio et `/mcp`), lanes Slurm configurables, suivi des GPU en direct, visualiseur Mol\*,
workers qui communiquent par fichiers sur un stockage partagé. nanoflipper reprend ce socle et concentre l'effort sur
ce qui est propre à la dynamique moléculaire.

**Mais c'est encore trois produits en un** : un builder scientifique, un gestionnaire de simulations longues et une
API/MCP. Quatre règles pour ne pas s'y noyer :

1. **Ne pas refaire CHARMM-GUI.** C'est plus de quinze ans de développement et des milliers de topologies validées.
   On **importe les archives CHARMM-GUI dès la première version** — Membrane Builder (tout-atome) *et* Martini Maker
   (gros grain) : les deux types de systèmes prioritaires marchent tout de suite. Le builder natif vient ensuite,
   Martini d'abord.
2. **Ne pas réinventer un ordonnanceur.** Slurm partage déjà les cartes entre Elsa, CryoPlug et les membres.
   nanoflipper est un **client Slurm**, comme CryoPlug.
3. **Tout est une « recette » déclarative.** Un système et son protocole se décrivent dans un document YAML/JSON validé
   par un schéma. L'interface et l'IA éditent la même recette, avec la même validation ; un « compilateur » la
   transforme en entrées GROMACS. Reproductible, versionnable, testable.
4. **Une tranche verticale fine avant d'élargir.** D'abord : archive CHARMM-GUI → job Slurm → courbes, de bout en bout.
   Ensuite seulement le builder natif.

---

## 2. Décisions (18/12/2026)

| Question | Décision | Conséquence |
|---|---|---|
| Systèmes prioritaires | **Protéines membranaires tout-atome** et **gros grain Martini** | import CHARMM-GUI (les deux) en phase 1 ; builder natif Martini avant le tout-atome ; protéines solubles plus tard |
| Compte qui soumet à Slurm | **Compte de service** de l'application | un compte Unix dédié sur les trois machines ; Slurm ne voit qu'un utilisateur, donc **quotas gérés par l'app** |
| Stockage des runs | **Stockage partagé** visible des trois machines | les workers communiquent par fichiers (comme CryoPlug) ; le serveur lit `log`/`edr`/`xtc` directement, sans copie |
| Hébergement | **nrrf-hpc, en Docker** | `/srv/data/…` monté au même chemin dans le conteneur ; Slurm joint par SSH sur les trois machines, nrrf-hpc compris |
| Utilisateurs | **Le labo seulement** | pas d'inscription, réseau interne, pas de SSO d'institut |
| Lien avec CryoPlug et Elsa | **Authentification mutualisée** et **Elsa pilote par MCP** | identité déléguée à CryoPlug (§8) ; le jeton personnel CryoPlug sert aussi pour nanoflipper ; MCP avancé en phase 3 |
| Moteur | **GROMACS seul** | un seul jeu de protocoles et de parseurs |
| GROMACS au registre | *en cours de vérification* | voir §12 |

---

## 3. Contraintes du labo

D'après la skill du labo « logiciels-slurm-labo » (décision de Rémi du 16/11/2026) :

| Machine  | Slurm | Partition | Cartes                                       |
|----------|-------|-----------|----------------------------------------------|
| nrrf-hpc | oui   | `gpu`     | 4 × A40 (partagées avec les services d'Elsa) |
| rfhpc6   | oui   | `gpu`     | 4 × A40                                      |
| rfws     | oui   | `gpu`     | 2 × A5000, 1 × A5500                         |
| flamenco, sevillana | non | — | pas de calcul GPU sans l'accord de Rémi → **exclues** |

- **Une seule installation** des logiciels scientifiques, dans `/srv/data/logiciels/<nom>/<version>/`, lue au
  **registre** (`registre-labo env <machine> <logiciel>`). nanoflipper n'installe rien sur les machines et n'écrit aucun
  chemin de logiciel en dur : ses scripts Slurm contiennent les lignes du registre. (Le conteneur de l'application
  elle-même n'embarque que des bibliothèques légères de lecture : gemmi, MDAnalysis, panedr. À valider avec Rémi.)
- **Tout calcul passe par Slurm** dès qu'il utilise un GPU ou dure plus d'une minute — y compris les étapes lourdes du
  builder (martinize2, insane, grompp sur un gros système).
- **Ne rien écrire** dans les espaces d'Elsa (`ZONE`, `OUTILS`, `DEPOTS`) : nanoflipper a son propre dossier.
- Comme pour CryoPlug, il faudra ajouter à la skill du labo une ligne « Pour la dynamique moléculaire, utilise
  nanoflipper (interface ou MCP) », pour qu'Elsa le préfère à un `gmx` lancé à la main.

---

## 4. Périmètre : ce qui vient quand

| Fonction | v0.1 (MVP) | v0.2 – v0.4 | Plus tard |
|---|---|---|---|
| Entrée | **archive CHARMM-GUI** : Membrane Builder (AA), Martini Maker (CG) | PDB/mmCIF, RCSB, AlphaFold DB, OPM | séquence → modèle (Boltz du registre) |
| Builder natif | — | **Martini** : martinize2 + orientation + insane | membranes tout-atome natives, ligands, protéines solubles |
| Champs de force | ceux de l'archive (CHARMM36m, Martini 2/3) | Martini 3 natif | CHARMM36m natif, Lipid21 |
| Protocole | celui de l'archive, durée et température modifiables | protocoles maison, restraints graduels, HMR (4 fs) | PLUMED, réplicas |
| Exécution | 1 cluster, 1 GPU par run, production en tranches | 3 clusters, placement auto, quotas | multi-GPU, `-multidir` |
| Suivi | statut, log, énergie, T, P, boîte | **aire par lipide, épaisseur**, RMSD, ns/jour, ETA, 3D en direct, alertes | analyses à la demande |
| Comptes | délégués à CryoPlug | projets partagés, rôles | — |
| IA | — | **MCP + skills** pour Elsa | prompts riches |

---

## 5. Architecture

```mermaid
flowchart LR
  subgraph clients [Clients]
    UI["Navigateur<br/>HTML/JS + Mol*"]
    AI["Elsa ou autre IA<br/>client MCP"]
  end
  subgraph nrrf [nrrf-hpc]
    subgraph docker [Conteneur nanoflipper]
      API["API FastAPI<br/>REST + /mcp"]
      CORE["Cœur métier<br/>recettes, builder, protocoles"]
      SCH["Planificateur<br/>soumission, suivi, parsing"]
      DB[("SQLite")]
    end
    CP["CryoPlug<br/>/api/me"]
  end
  subgraph labo [Clusters Slurm]
    S1["nrrf-hpc<br/>4 A40"]
    S2["rfhpc6<br/>4 A40"]
    S3["rfws<br/>2 A5000 + A5500"]
  end
  FS[("Stockage partagé<br/>/srv/data/nanoflipper")]
  UI --> API
  AI --> API
  API -->|"qui est connecté ?"| CP
  API --> CORE
  CORE --> DB
  SCH --> DB
  SCH -->|"SSH : sbatch, squeue, sacct"| S1
  SCH -->|"SSH"| S2
  SCH -->|"SSH"| S3
  S1 --> FS
  S2 --> FS
  S3 --> FS
  SCH -->|"lecture directe"| FS
```

**Principe « API-first »** : l'interface web et le serveur MCP appellent la même couche de services. Aucune logique
métier dans le front ni dans le MCP.

### Stack : le socle de CryoPlug

Même mainteneur, même serveur, mêmes contraintes : nanoflipper reprend les choix de CryoPlug plutôt qu'une stack
différente (la v1 de ce plan proposait PostgreSQL, Redis et React ; ils n'apportent rien ici et doubleraient
l'entretien).

| Couche | Choix | Repris de CryoPlug |
|---|---|---|
| Backend | Python ≥ 3.10, FastAPI, Pydantic (schéma des recettes) | `server/app.py` |
| Persistance | **SQLite**, écrit par le seul serveur | `db.py` |
| Workers | un **script bash généré** par run, qui rend compte **par fichiers** dans le dossier du run (`events.tsv`, `job.log`) : sûr sur stockage partagé, rien à ouvrir ni à installer sur les nœuds | le principe de `worker.py`, sans Python côté nœud ; `scheduler.py` |
| Exécution | une **lane Slurm par machine**, commandes `ssh <machine> sbatch …`, script = gabarit + lignes du registre | `lanes.py` (`submit_cmd`, `status_cmd`, `kill_cmd`) |
| Suivi matériel | GPU, file, partitions (`sinfo`, `squeue`, `nvidia-smi` par SSH) | `monitor.py`, page *Resources* |
| Front | HTML/CSS/JS en modules, **sans étape de build** ; Mol\* servi en local | `web/`, `fetch-viewer` |
| Courbes | module de courbes de CryoPlug, ou uPlot | `web/js/plots.js` |
| MCP | serveur maison stdio + Streamable HTTP (`/mcp`), OpenAPI pour Open WebUI, skills | `agent/` |
| Auth | **déléguée à CryoPlug** (§8) | mécanisme `[external_login]`, dans l'autre sens |
| Tests | faux exécutables (`gmx`, `sbatch`, `squeue`) + un vrai GROMACS en CI (conda-forge, jamais sur les machines du labo) | `tests/fakes` |
| Déploiement | Docker sur nrrf-hpc, `/srv/data/nanoflipper` monté **au même chemin** dans le conteneur | (CryoPlug : systemd) |

Si nanoflipper et CryoPlug finissent par dupliquer beaucoup de code (auth, lanes, MCP, moniteur), on en extraira un
paquet commun — après la phase 4, quand on verra ce qui est vraiment partagé.

### Modèle de données (première version)

- **Project** (propriétaire, membres, rôles) — l'utilisateur vient de CryoPlug, nanoflipper ne garde que son nom
- **Structure** : fichiers d'entrée (archive CHARMM-GUI, PDB, OPM…)
- **SystemRecipe** : la recette versionnée (immuable une fois construite)
- **Build** : construction → `.gro`, `topol.top`, `.itp`, `index.ndx`, rapport
- **Simulation** : protocole (minimisation, équilibrations, production) attaché à un Build
- **Job** : un job Slurm (lane, id, GPU, état, tranche, chaînage)
- **Artifact**, **Analysis**, **AuditLog**, **Quota**

### Exemples de recettes

Import tout-atome (phase 1) :

```yaml
system:
  name: maproteine-popc-aa
  import: { charmm_gui: maproteine_membrane.tgz }   # Membrane Builder, sortie GROMACS
protocol:
  from_import: true             # minimisation + équilibrations de l'archive
  production: { time_ns: 500, temperature_K: 310 }
resources: { lane: auto, gpus: 1, chunk_walltime: "24:00:00" }
```

Builder natif Martini (phase 5) :

```yaml
system:
  name: maproteine-popc-chol-cg
  resolution: martini3
  components:
    - protein: { source: upload, file: maproteine.pdb }
  coarse_grain: { tool: martinize2, elastic_network: true }
  orientation: { method: opm }                     # ou ppm, ou manuelle dans le visualiseur
  membrane:
    upper: { POPC: 0.7, CHOL: 0.3 }
    lower: { POPC: 0.7, CHOL: 0.3 }
    box_xy_nm: 15
  solvent: { ions: { neutralize: true, salt: NaCl, concentration_M: 0.15 } }
protocol:
  - { step: minimization }
  - { step: npt, time_ns: 10, timestep_fs: 10, restraints: protein, pressure: semiisotropic }
  - { step: production, time_ns: 2000, timestep_fs: 20, pressure: semiisotropic }
resources: { lane: auto, gpus: 1 }
```

### Arborescence du dépôt

```
nanoflipper/
  nanoflipper/
    config.py     configuration TOML (serveur, auth, quotas, registre, builder, lanes)
    db.py         SQLite : projets, simulations et builds, journal d'audit
    jobscript.py  le script bash d'un run ou d'un build, la lecture de ses événements
    lanes.py      lane locale, lane Slurm par SSH, cartes graphiques, registre du labo
    manager.py    projets, import (dossier, archive), simulations, builds, fichiers
    scheduler.py  soumission, suivi, tranches, placement automatique, quotas
    gmxfiles.py   lecture du .log et du .edr de GROMACS, structures sans eau
    builder.py    builders : recettes, protocoles .mdp, étapes de construction
    server/       API REST, auth déléguée à CryoPlug
    agent/        outils pour IA, serveur MCP (stdio, HTTP), skill
    web/          interface (sans build), courbes, assistant de construction, page Mol*
  tests/          faux exécutables, bicouche jouet, tests avec les vrais outils
  deploy/         Dockerfile, compose, exemple de configuration
  docs/           plan, guide d'utilisation, mise en service
```

---

## 6. Le builder

### Import CHARMM-GUI (phase 1)

Une archive CHARMM-GUI « GROMACS » contient `topol.top`, `toppar/`, `index.ndx`, la structure d'entrée et des
`stepN_*.mdp` (minimisation, équilibrations successives à restraints décroissants, production). La numérotation varie
selon le module (Membrane Builder, Martini Maker…) : l'import détecte les fichiers par motif, montre le système dans
Mol\*, résume ce qu'il a trouvé (nombre d'atomes ou de billes, lipides par feuillet, ions, boîte, champ de force), et
lance le protocole tel quel ou avec la durée et la température modifiées.

C'est la fonctionnalité au meilleur rapport valeur/effort du projet, et elle couvre d'emblée les deux priorités.

### Builder natif, Martini d'abord (phase 5)

| Étape | Outils | Remarques |
|---|---|---|
| Structure | upload, RCSB, AlphaFold DB, **OPM** (déjà orientée) ; gemmi | chaînes, hétéroatomes |
| Réparation | PDBFixer (au registre, dans `openmm`) | atomes et boucles manquants |
| Gros grain | **martinize2** (vermouth), Martini 3 | réseau élastique ou modèle Go ; structure secondaire (DSSP) |
| Orientation | OPM si la protéine y est, sinon PPM ; ajustement manuel dans Mol\* | plan de membrane affiché en direct |
| Membrane, solvant, ions | **insane** | composition par feuillet (asymétrie), taille de boîte |
| Protocole | gabarits Martini 3 : reaction-field, pression semi-isotrope, pas de 20 fs après équilibration | |

### Membranes tout-atome natives (phase 6, ouverte)

La partie la plus difficile à faire soi-même. Pistes à évaluer sur les systèmes de référence :

- **Rétro-mapping** d'un système Martini équilibré vers le tout-atome (**CG2AT2**) : réutilise tout le builder Martini.
- **packmol-memgen** (AmberTools, lipides Lipid21) ou `Modeller.addMembrane` d'OpenMM, puis conversion GROMACS.
- Rester sur l'import CHARMM-GUI pour le tout-atome si ces pistes ne donnent pas des systèmes aussi propres.

### Expérience utilisateur

- Un assistant en étapes (structure → gros grain → orientation → membrane → solvant/ions → protocole → ressources),
  avec un **Mol\* qui se met à jour à chaque étape** : la protéine, le plan de la membrane, la boîte en fil de fer,
  les lipides par feuillet.
- **Estimations instantanées** avant tout calcul : nombre de lipides par feuillet, de billes ou d'atomes, d'ions, et
  ns/jour attendus sur A40 ou A5000 (table de benchmarks mesurée une fois sur vos cartes).
- La recette est **toujours visible et éditable en YAML**.

---

## 7. Exécution, machines et GPU

- **Compte de service** : un compte Unix dédié (par exemple `nanoflipper`) sur les trois machines, avec une clé SSH
  détenue par le conteneur et une association Slurm. Chaque job porte le nom de la personne (`--job-name=nf-<user>-<run>`,
  `--comment`) pour qu'on sache à qui il est dans `squeue`.
- **Quotas** : Slurm ne voit qu'un utilisateur, donc l'équité entre membres passe par l'app (GPU simultanés par
  personne, file interne).
- **Soumission** : `ssh <machine> sbatch --parsable <script>` ; le script vient d'un gabarit qui contient les lignes de
  `registre-labo env <machine> gromacs`. Suivi par `squeue` / `sacct`, arrêt par `scancel` — uniquement des jobs de l'app.
- **Sécurité des commandes** : aucune chaîne venue d'un utilisateur ou d'une IA n'entre dans un shell. Gabarits
  seulement, identifiants validés par liste blanche, `shlex.quote` partout.
- **Longs runs** : production en tranches (`gmx mdrun -cpi state.cpt -maxh …`) chaînées par `--dependency=afterok` ;
  « prolonger » = `gmx convert-tpr -extend` + nouvelle tranche. Un run survit aux redémarrages et aux limites de temps.
- **GROMACS sur GPU** : `-nb gpu -pme gpu -bonded gpu -update gpu`, 1 GPU par run au départ.
- **Tableau de bord** : chaque carte des trois machines, qui l'occupe (y compris les jobs d'Elsa, de CryoPlug et des
  membres, en lecture seule), la file, la charge.
- **Placement** : « auto » choisit la machine qui a une carte libre du type demandé ; ensuite Slurm arbitre.

---

## 8. Comptes et authentification : déléguées à CryoPlug

nanoflipper **ne gère aucun mot de passe**. Il demande à CryoPlug qui est la personne, avec l'adresse « qui est
connecté ? » de CryoPlug (`GET /api/me`) — le mécanisme `[external_login]` que CryoPlug offre déjà pour Open WebUI,
appliqué dans l'autre sens :

- **Navigateur** : le cookie de session de CryoPlug (`cryoplug_session_<port>`) est envoyé à tous les ports d'une même
  machine. Ouvert avec le même nom de serveur (`https://nrrf-hpc:…`), nanoflipper le transmet à CryoPlug et reçoit le
  compte. Pas de deuxième connexion ; sans session, la page renvoie vers la connexion de CryoPlug.
- **IA (Elsa, Claude Code…)** : le **jeton personnel CryoPlug** (*Settings › AI agents*) en `Authorization: Bearer`,
  vérifié de la même façon. **Un seul jeton pour les deux applications.**
- Réponse gardée 60 s ; un compte désactivé dans CryoPlug est refusé dans la minute.
- nanoflipper garde ses propres droits : projets, membres, quotas. Les administrateurs sont ceux de CryoPlug (ou une
  liste dans la configuration).
- Un **compte administrateur local de secours** permet d'entrer si CryoPlug est arrêté.
- Les cookies et jetons ne sont envoyés qu'à l'adresse de CryoPlug configurée (localhost), jamais ailleurs.
- **Journal d'audit** de toutes les actions, qu'elles viennent de l'interface ou d'une IA.

Vérifié dans le code de CryoPlug (`server/auth.py`, 18/12/2026) : `/api/me` accepte les jetons API (ils ne sont
refusés que sur les comptes, les jetons, les réglages et les lanes), et le contrôle d'origine ne porte que sur les
requêtes qui modifient quelque chose, pas sur un `GET`. Rien à changer dans CryoPlug pour démarrer.

---

## 9. Suivi et visualisation des simulations

- **Statut** : état Slurm, étape du protocole, ns simulés, **ns/jour et ETA** (lus dans `md.log`).
- **Courbes** : lecture incrémentale du `.edr` (panedr) → énergie potentielle, T, P, densité, **dimensions de boîte
  x/y/z** (indispensables en pression semi-isotrope).
- **Membrane** : **aire par lipide**, **épaisseur** de la bicouche, position et inclinaison de la protéine dans la
  membrane, RMSD ; plus tard paramètres d'ordre des chaînes.
- **3D en direct** : dernière frame extraite toutes les N minutes et affichée dans Mol\* ; lecture d'une trajectoire
  allégée (sans eau, ~1 frame/ns) pendant que le run tourne. Le stockage étant partagé, le serveur lit les fichiers
  directement. Fait (version 1.0.0rc6) : film de chaque étape (300 images au plus) et film semi-direct, une image par
  point de reprise ; voir la refonte du visualisateur en §11.
- **Alertes** : job en échec, avertissements LINCS, NaN, dérive de température, boîte qui s'effondre → bandeau,
  notification et réponse claire à l'IA.
- **Téléchargement** : la recette, les entrées, les sorties, et un script pour tout relancer à la main sans l'app.

---

## 10. Serveur MCP et skills (pour Elsa)

Elsa est la première utilisatrice IA : le MCP arrive en **phase 3**, juste après la tranche verticale. Il reprend
`cryoplug/agent` (stdio et `/mcp`, OpenAPI pour Open WebUI, descriptions en français et en anglais, erreurs qui disent
quoi corriger) et ses conventions de noms.

| Outil | Rôle |
|---|---|
| `server_status` | point de départ : compte, lanes et GPU libres, quotas, projets |
| `get_recipe_schema` | le schéma des recettes, pour que l'IA sache ce qui est valide |
| `list_projects`, `get_project`, `create_project` | les projets |
| `import_charmm_gui` | importer une archive déjà sur le stockage |
| `validate_recipe` | vérification à blanc, avec explications et estimations (lipides, billes, ns/jour) |
| `create_system`, `build_system` | créer et construire un système |
| `submit_simulation` | lancer un protocole sur des ressources |
| `get_simulation`, `get_metrics`, `get_log_tail`, `wait_for_simulations` | suivre un run |
| `extend_simulation`, `kill_simulation` | piloter un run (`kill` déclaré destructif : le client demande confirmation) |
| `run_analysis` | aire par lipide, épaisseur, RMSD, contacts… |

- **Garde-fous** : droits du jeton, quotas GPU, `validate_recipe` avant tout `submit`, pas de commande arbitraire,
  journal d'audit. Une IA qui lance des jobs GPU est bornée exactement comme un humain.
- **Skills** livrées avec nanoflipper (comme celles de CryoPlug) : méthode de travail, valeurs par défaut Martini et
  CHARMM36m, protocoles d'équilibration des membranes, signaux d'alerte (aire par lipide hors norme, protéine qui
  sort de la membrane…), et consigne de consulter la personne avant un run GPU long.

---

## 11. Feuille de route

### État à la version 1.0.0rc6

| Phase | Contenu | État |
|---|---|---|
| 0 | Socle : serveur, lanes Slurm, script de job, auth CryoPlug, interface, Docker, CI | fait |
| 1 | Import d'archive CHARMM-GUI, lancement, tranches sous limite de temps, téléchargement | fait ; la reconnaissance des archives reste à valider sur de vraies archives |
| 2 | Suivi : avancement, ns/jour, temps restant, courbes, 3D en cours de calcul, prolongation | fait ; les analyses de trajectoire (aire par lipide, épaisseur, RMSD) sont venues avec la phase 7 ; alertes par webhook |
| 3 | Serveur MCP et skill | fait, vérifié avec le SDK MCP officiel ; essais avec Elsa à faire |
| 4 | Trois machines, cartes graphiques, placement automatique, quotas, projets partagés | fait ; `nvidia-smi` et Slurm réels à valider |
| 5 | Builder natif Martini (martinize2, insane), assistant avec aperçu | fait, vérifié avec les vrais outils ; plus un builder de protéine soluble tout-atome |
| 6 | Builder natif tout-atome | fait : éditeur de scène 3D (protéines et petites molécules placées librement, bicouche, eau, ions) construit par AmberTools (packmol-memgen, tleap) et converti pour GROMACS ; vérifié avec les vrais outils. Champs de force AMBER seulement (CHARMM36 par CHARMM-GUI) ; petites molécules en GAFF2 (antechamber, charges AM1-BCC), états de protonation par pKa (PROPKA), coiffes ACE/NME |
| 7 | Analyses à la demande, figures, export complet d'un projet | fait : analyses (RMSD, RMSF, rayon de giration, densité, épaisseur, aire par lipide, film de la trajectoire), réplicas et leur comparaison (moyenne ± erreur standard), notifications, figures exportables en SVG, export complet d'un projet en zip avec sa description |

**Refonte du visualisateur 3D (21/12/2026, version 1.0.0rc6).** À la demande : une vue plus simple à prendre en
main, d'autres représentations (bâtons, surfaces, rubans, hydrophobicité, charges), la lecture des films des
simulations et un mode direct. Fait : une page en trois modes (structure, film, direct) avec un panneau par sorte de
molécule (protéine, acides nucléiques, lipides, stérols, autres, ions, eau), chacune avec sa représentation (dont les
billes Martini à leur taille), sa couleur et son opacité ; six styles prêts à l'emploi ; une légende qui donne l'échelle
et sa source (Wimley–White pour l'hydrophobicité, Martini 3 pour les billes) ; image PNG, plein écran, raccourcis
clavier, survol qui nomme l'atome, sa bille et sa charge. Les liaisons et les charges partielles viennent de la
topologie que grompp écrit en entier à la première étape (`-pp`), réduite par le serveur au format que Mol\* lit ; à
défaut, de `topol.top` et de ses includes du dossier. Le job fait le film de chaque étape à sa fin (sans l'eau,
molécules entières, centré sur les phosphates) et, pendant l'étape, ajoute une image au film direct à chaque point de
reprise. Vérifié dans un navigateur sur des films faits par GROMACS 2026.3 : une protéine dans une bicouche Martini, un
peptide dans une bicouche tout-atome (26 211 atomes). Deux défauts trouvés en chemin et corrigés : un film centré sur un peptide
coupait la bicouche en deux (le centrage se fait d'abord sur les lipides) ; et le lecteur de topologie de Mol\*
fusionnait deux molécules voisines d'un seul résidu quand elles portaient le même numéro (un ion après un ion) : le
serveur renumérote ces molécules, les protéines gardent leurs numéros. Les simulations lancées avant cette version
n'ont pas de films ; leurs structures restent visibles.

**Refonte des builders (19/12/2026, version 1.0.0rc5).** À la demande : un éditeur plus intuitif et plus de
réglages, « avec toute la précision qu'un outil scientifique demande ». Fait : un build qui ne peut pas tourner dit
pourquoi, avant et après le lancement (outils manquants cherchés sur la machine, messages de GROMACS et de tleap
relus) ; panneau en six étapes, description de chaque réglage ; bibliothèque de 257 lipides tout-atome et quatre
stérols expérimentaux, lue dans la table de PACKMOL-Memgen ; membranes connues (*E. coli*, *B. subtilis*,
érythrocyte) dont chaque nombre a été relu dans l'article par deux lectures indépendantes, avec ce que le modèle
laisse de côté ; eau OPC3, rayon de coupure, thermostat, barostat, pas d'écriture, graine, effort d'empaquetage ;
réseau élastique et pas de temps pour Martini ; choix à la main du réglage GPU/CPU de `mdrun` ; relecture de la
recette par le serveur avant le build. Vérifié avec les vrais outils (AmberTools 26, GROMACS 2026.3) : protéine dans
OPC3 avec Nose-Hoover et Parrinello-Rahman, membrane d'*E. coli* (tout-atome et Martini), bicouche à l'ergostérol,
bicouche dans OPC : construits puis simulés jusqu'à la production. La membrane d'érythrocyte, la plus chargée en
espèces, a révélé deux vrais défauts, corrigés : l'arrondi des charges des sphingomyélines faisait refuser le système
par grompp (la conversion ramène désormais chaque molécule à une charge entière) ; et un empaquetage « fast » y
laissait des atomes superposés (0,09 Å), d'où une force infinie et une minimisation qui ne bougeait pas — le build
calcule maintenant les forces une fois avant de rendre le système et s'arrête avec la raison, et une simulation
dont la minimisation ne démarre pas le dit au lieu d'échouer à l'étape suivante. Avec l'empaquetage « standard », la
même membrane se construit et se simule jusqu'à la production. Au premier essai du labo, packmol-memgen 2025.1.29 a refusé l'option `--cpus` (apparue en 2026) : elle n'est
plus donnée qu'aux versions qui la connaissent, et une option refusée est maintenant dite sur la page du build. En
le vérifiant avec AmberTools 25.3, un autre défaut est apparu et a été corrigé : une scène avec une protéine et un
stérol de Lipid_ext échouait au premier tleap, quelle que soit la version. La même scène (villine, cholestérol,
ergostérol) a ensuite été construite avec AmberTools 25 et simulée jusqu'à la production. Deuxième essai du labo :
packmol-memgen ne trouvait pas `packmol`, qu'il ne cherche que dans `$AMBERHOME/bin` (AmberTools était dans le PATH,
sans `AMBERHOME`) ; il reçoit maintenant le chemin du `packmol` du PATH, cherché avant le build. Et le numéro d'un
projet supprimé était redonné au suivant, avec son dossier encore plein : un numéro n'est plus jamais redonné, et un
dossier existant n'est jamais réutilisé. Vérifié dans un environnement comme celui du labo (AmberTools 25 dans le
PATH, pas d'`AMBERHOME`) : bicouche d'*E. coli* seule, villine et benzamidine dans un octaèdre, protéine dans l'eau
(GROMACS), villine dans une membrane Martini, chacune construite puis simulée jusqu'à la production, après la
suppression d'un projet. Troisième essai, sur une station de travail à GPU : GROMACS refusait `-ntomp` sans
nombre de rangs (« When using GPUs… ») ; les options de mdrun suivent maintenant ce que le GROMACS de la machine dit
de lui-même à chaque lancement (thread-MPI ou MPI, CUDA, OpenCL ou pas de GPU), d'après les conditions lues dans les
sources de GROMACS 2026 et reproduites par le faux `gmx` des tests ; le benchmark n'essaie plus ce qu'OpenCL ne sait
pas faire ; `init` donne à la lane locale les cartes de la machine, et le test d'une lane dit celles qu'elle ne gère
pas. Puis un parcours complet de l'interface dans un navigateur, sur une installation neuve faite comme celle du
labo (`init`, lane sans options, AmberTools 25 sans `AMBERHOME`, vrais GROMACS et outils Martini) : projets, import
d'une archive, simulation suivie, arrêtée, reprise et prolongée, les trois builders, analyse, benchmark, réplicas,
ressources, agents, export, mode sombre, suppressions. Onze défauts corrigés : Mol* et three.js absents d'une
installation neuve (le serveur les télécharge maintenant), 8 threads par job sur une machine de 4 cœurs, un bouton
« Build without this protein » qui retirait la protéine, « [object Object] » dans la recette d'un build, le nom
interne du builder, l'étiquette « killed » d'une simulation arrêtée par son propriétaire, la commande affichée par le
benchmark (pas celle qui a tourné), une topologie AMBER stockée sans compression dans l'export, « at most 0 at a
time » pour un quota illimité, une « moyenne entre réplicas » faite d'un seul réplica, et le compteur des simulations
en retard d'une page. Reste à valider au labo : l'option de `mdrun` retirée
des minimisations (`-update gpu`), qui n'a pas pu être essayée sans carte graphique. Non fait : cardiolipine, lysyl-PG et chaînes ramifiées, absents des
champs de force installés ; CHARMM36 (construire dans CHARMM-GUI et importer).

**Plan vitesse (19/12/2026).** Écrire un moteur plus rapide que GROMACS a été écarté : à algorithme égal le gain
n'existe pas. Quatre leviers ont été ajoutés à la place : un job de benchmark qui mesure les réglages de `mdrun` sur
la machine et garde le meilleur ; un pas de 4 fs (masses des hydrogènes réparties) ; une boîte en octaèdre tronqué
pour les systèmes sans membrane ; le partage d'une carte entre jobs. Mesuré hors du labo, sur CPU : ×2 pour le pas de
4 fs, 25 % d'atomes en moins pour l'octaèdre. Les gains sur GPU restent à mesurer sur les A40 avec le benchmark.

Écarts au plan, en plus de ceux de la phase 0 ci-dessous :

- **Le serveur lit lui-même les fichiers de GROMACS** (`.log`, `.edr`) avec un lecteur en Python pur, vérifié contre
  `gmx energy` : pas de GROMACS ni de bibliothèque d'analyse dans l'image.
- **Les tranches passent par `mdrun -maxh`** et une relance par le planificateur, pas par `--dependency=afterok` :
  un seul job Slurm par simulation à la fois, et la relance n'a lieu que si la simulation a avancé.
- **Un build est une simulation d'un genre particulier** (mêmes lanes, même suivi), et non un objet « système » à
  part : il laisse un dossier d'entrées d'où l'on crée une simulation.
- **L'orientation de la protéine dans la membrane** est laissée à la structure fournie (OPM) ou à insane ; pas de
  calcul OPM/PPM intégré.

### Plan d'origine


Durées : ordre de grandeur pour une personne à temps plein, assistée par IA.

**Phase 0 — Cadrage et socle (1 à 2 semaines)** — *socle réalisé le 18/12/2026*
- Avec Rémi : compte de service et clés SSH, dossier `/srv/data/nanoflipper`, Docker et port sur nrrf-hpc, outils au
  registre (§12). **Reste à faire** : c'est ce qui permet la mise en service.
- Squelette repris de CryoPlug (serveur, SQLite, planificateur, lanes, web sans build, Mol\*), auth déléguée à
  CryoPlug, CI avec faux exécutables et un vrai GROMACS (conda-forge) sur une petite bicouche. **Fait.**

État du socle :

| Brique | État |
|---|---|
| Projets, membres, simulations depuis un dossier d'entrées GROMACS (détection structure / topologie / index / étapes) | fait |
| Script de job relançable, lanes locale et Slurm (`ssh` + `sbatch`), planificateur, quotas par personne | fait ; Slurm et SSH testés avec de faux exécutables seulement |
| Arrêt et reprise depuis le point de contrôle, y compris à la limite de temps Slurm | fait, vérifié avec GROMACS 2026.3 |
| Auth déléguée à CryoPlug (cookie ou jeton), compte de secours | fait ; testée contre un faux CryoPlug |
| Interface (projets, simulation, ressources) et page 3D Mol\* | fait, vérifiée dans un navigateur |
| Image Docker, compose, exemple de configuration nrrf-hpc | fait ; image construite et démarrée, pas encore sur nrrf-hpc |
| CI : tests (Python 3.10, 3.12, 3.13), vrai GROMACS, image Docker | en place, verte |

Écarts au plan :

- **Le job est un script bash**, pas un worker Python comme dans CryoPlug : rien à installer sur les nœuds, ce qui
  colle à la règle du labo. Le serveur lit `events.tsv` et `job.log`.
- **Le test avec le vrai GROMACS porte sur une bicouche « jouet »** (lipides à trois billes, niveaux de Lennard-Jones
  dans l'esprit de Martini) plutôt que sur une vraie bicouche Martini : aucun champ de force à télécharger, et le
  test passe par les mêmes chemins (index, deux groupes de thermostat, pression semi-isotrope, chaîne d'étapes
  reprises). La vraie bicouche Martini 3 de référence arrive avec l'import Martini Maker de la phase 1.
- **Constat utile** : arrêté par un signal, `mdrun` écrit son point de reprise sans `.gro` final et sort avec le
  code 1 ; le script s'appuie sur l'absence du `.gro`, pas sur le code de sortie.

**Phase 1 — Tranche verticale (3 à 4 semaines)** ← le jalon qui compte
- Import CHARMM-GUI (Membrane Builder et Martini Maker) → aperçu Mol\* → protocole de l'archive → `sbatch` sur
  **une** machine (rfhpc6) → statut, log, courbes énergie/T/P/boîte → téléchargement. Production en tranches.
- Livrable : une protéine membranaire tout-atome et un système Martini lancés depuis le navigateur.

**Phase 2 — Suivi et visualisation (≈ 3 semaines)**
- Aire par lipide, épaisseur, RMSD, ns/jour, ETA, 3D en direct, trajectoire allégée, alertes, prolonger/arrêter.

**Phase 3 — MCP et skills pour Elsa (≈ 2 semaines)**
- Jeton CryoPlug, outils MCP, skills, essais avec Elsa sur des scénarios réels (« importe cette archive et lance 1 µs
  sur une A40 libre ») ; ligne ajoutée à la skill du labo.

**Phase 4 — Trois machines et GPU (2 à 3 semaines)**
- Lanes nrrf-hpc, rfhpc6 et rfws, tableau de bord GPU, placement automatique, quotas, projets partagés.

**Phase 5 — Builder natif Martini (4 à 6 semaines)**
- martinize2, orientation OPM/PPM, insane, assistant avec aperçu en direct, protocoles Martini 3.

**Phase 6 — Builder natif tout-atome (ouverte)**
- Rétro-mapping CG2AT2 ou packmol-memgen, évalués sur les systèmes de référence ; puis ligands et protéines solubles.

**Phase 7 — Analyses, partage, reproductibilité**
- Analyses à la demande, figures exportables, export complet d'un projet (recette + entrées + scripts).

Phases 0 à 4 : environ **3 mois** pour un outil utile au quotidien, MCP compris.

### Systèmes de référence (tests de non-régression)

Chaque modification est vérifiée sur une petite collection : `grompp` sans avertissement, minimisation qui converge,
équilibration stable (température, dimensions de boîte, aire par lipide dans les valeurs attendues).

- Une petite bicouche POPC en Martini 3 construite par insane (test de CI, quelques secondes) — en phase 0, une
  bicouche jouet sans champ de force externe tient ce rôle (`tests/toy_bilayer.py`)
- Une bicouche POPC tout-atome issue de CHARMM-GUI
- Une protéine membranaire du labo, en Martini Maker et en Membrane Builder

---

## 12. Ce qui reste à vérifier ou à demander

**À vérifier au registre** (sur nrrf-hpc) :

```bash
L=/srv/data/Elsa_AI/infra/claude-science/registre-labo
for s in gromacs plumed martinize2 vermouth insane cg2at packmol ambertools; do echo "== $s"; "$L" cherche "$s"; done
```

```bash
L=/srv/data/Elsa_AI/infra/claude-science/registre-labo; "$L" trouve martini; "$L" trouve membrane
```

| Outil | Indispensable pour | Si absent |
|---|---|---|
| GROMACS (CUDA) | tout | demande à Elsa **avant la phase 1** |
| martinize2 (vermouth), insane | builder Martini | demande avant la phase 5 |
| CG2AT2, AmberTools (packmol-memgen) | membranes tout-atome natives | à décider en phase 6 |
| PLUMED | plus tard | — |

**À demander à Rémi** :

1. Créer le compte de service sur nrrf-hpc, rfhpc6 et rfws (clé SSH, association Slurm).
2. Un dossier `/srv/data/nanoflipper` en écriture pour ce compte, lisible par les membres (groupe).
3. Docker et un port sur nrrf-hpc pour le conteneur ; les bibliothèques de lecture (gemmi, MDAnalysis, panedr) dans
   l'image sont-elles acceptables au regard de la règle « une seule installation » ?
4. L'adresse de CryoPlug sur nrrf-hpc, et son accord pour s'en servir de fournisseur d'identité.

**À choisir ensemble plus tard** : les protéines membranaires et compositions lipidiques des systèmes de référence.

---

## 13. Risques

| Risque | Effet | Parade |
|---|---|---|
| Périmètre du builder | rien ne tourne avant des mois | import CHARMM-GUI d'abord, Martini natif avant le tout-atome |
| Erreurs scientifiques silencieuses | simulations fausses mais « qui tournent » | valeurs par défaut de la littérature, avertissements `grompp` affichés, systèmes de référence en CI, alertes membranaires |
| Règles du labo | app refusée ou conflits de GPU | Slurm + registre dès la phase 1, validation avec Rémi en phase 0 |
| Compte de service unique | un membre peut monopoliser les cartes | quotas dans l'app, nom de la personne sur chaque job |
| Dépendance à CryoPlug pour la connexion | CryoPlug arrêté = plus de connexion | cache de 60 s, compte administrateur local de secours |
| Sécurité | une app (et une IA) qui lance des commandes sur les serveurs | gabarits sans interpolation, droits des jetons, réseau interne, audit |
| Volume de données | trajectoires de 10–100 Go par run | les fichiers restent sur le stockage partagé ; l'app ne garde que métadonnées et extraits |
| Code dupliqué avec CryoPlug | corrections à faire deux fois | paquet commun extrait après la phase 4 si la duplication se confirme |
