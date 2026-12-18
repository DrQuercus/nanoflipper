# nanoflipper — plan d'attaque

> Application web de dynamique moléculaire : un **builder** de systèmes (dans l'esprit de CHARMM-GUI) avec un visualiseur
> en direct, un **gestionnaire de simulations** (GROMACS d'abord) avec suivi et visualisation en cours de calcul, la
> **gestion des machines et des GPU** du labo, des **comptes utilisateurs**, et un **serveur MCP** pour piloter le tout
> depuis une IA externe.
>
> Statut : document de cadrage, rédigé le 18/12/2026, avant toute ligne de code.

---

## 1. Avis général

**Le projet a du sens.** Le besoin est réel : monter un système propre prend du temps, CHARMM-GUI est excellent mais
déconnecté de vos machines, et suivre des runs GROMACS sur plusieurs serveurs se fait à la main (`ssh`, `tail`,
`gmx energy`, xmgrace…). Une seule interface qui va du PDB aux courbes, et qu'une IA peut piloter, fera gagner beaucoup
de temps.

**Mais c'est trois ou quatre produits en un** : un builder scientifique, un orchestrateur de calculs, une plateforme
web multi-utilisateur et une API/MCP. Chacun peut absorber des mois. Quatre règles pour ne pas s'y noyer :

1. **Ne pas refaire CHARMM-GUI.** C'est plus de quinze ans de développement et des milliers de topologies validées
   (membranes, glycanes, PTM, ligands CGenFF…). On assemble des briques open source éprouvées (PDBFixer, `gmx pdb2gmx`,
   OpenFF, acpype, packmol-memgen, insane/martinize2…) et on **importe les archives CHARMM-GUI dès la première version** :
   on obtient tout de suite les systèmes membranaires sans les reconstruire.
2. **Ne pas réinventer un ordonnanceur.** Le labo a déjà Slurm sur nrrf-hpc, rfhpc6 et rfws, et c'est Slurm qui partage
   les cartes entre Elsa, CryoPlug et les membres. L'application est un **client Slurm**, pas un scheduler.
3. **Tout est une « recette » déclarative.** Un système et son protocole se décrivent dans un document JSON/YAML validé
   par un schéma. L'interface édite la recette, l'IA (via MCP) édite la recette, un « compilateur » la transforme en
   entrées GROMACS. Reproductible, versionnable, testable, et la même validation pour l'humain et pour l'IA.
4. **Une tranche verticale fine avant d'élargir.** D'abord : PDB → protéine solvatée → job Slurm → courbes, de bout en
   bout. Ensuite seulement : ligands, membranes, Martini… Le builder est un puits sans fond ; s'il passe en premier, rien
   ne tourne avant six mois.

---

## 2. Contraintes du labo (à respecter dès la conception)

D'après la skill du labo « logiciels-slurm-labo » (décision de Rémi du 16/11/2026) :

| Machine  | Slurm | Partition | Cartes                                       |
|----------|-------|-----------|----------------------------------------------|
| nrrf-hpc | oui   | `gpu`     | 4 × A40 (partagées avec les services d'Elsa) |
| rfhpc6   | oui   | `gpu`     | 4 × A40                                      |
| rfws     | oui   | `gpu`     | 2 × A5000, 1 × A5500                         |
| flamenco, sevillana | non | — | pas de calcul GPU sans l'accord de Rémi → **exclues** de l'app |

- **Une seule installation** des logiciels scientifiques, dans `/srv/data/logiciels/<nom>/<version>/`, lue au
  **registre** (`registre-labo env <machine> <logiciel>` donne les lignes à mettre dans le job). L'app ne doit **rien
  installer** sur les machines et ne jamais écrire de chemin de logiciel en dur : elle génère ses scripts Slurm avec les
  lignes du registre.
- **Tout calcul passe par Slurm** (`sbatch`) dès qu'il utilise un GPU ou dure plus d'une minute — y compris, donc, les
  étapes lourdes du builder (packmol, paramétrage de ligands).
- **Précédent : CryoPlug** est déjà une application web qui soumet à Slurm et expose un serveur MCP avec des jetons
  personnels (Réglages > AI agents). nanoflipper devrait suivre les mêmes conventions, voire mutualiser l'authentification
  et les jetons.
- **À vérifier au registre** : GROMACS (version, build CUDA), PLUMED, packmol, AmberTools (acpype, packmol-memgen),
  OpenFF. OpenMM et PDBFixer y sont déjà (`openmm`). Ce qui manque passe par Elsa (recette) puis un administrateur.

---

## 3. Périmètre : ce qui vient quand

| Fonction | v0.1 (MVP) | v0.2 – v0.4 | Plus tard |
|---|---|---|---|
| Entrée | upload PDB/mmCIF, RCSB, AlphaFold DB | multimères, sélection de chaînes | séquence → modèle (Boltz/ColabFold du registre) |
| Systèmes | protéine soluble, eau, ions | ligands (OpenFF / GAFF2), membranes tout-atome | Martini (CG), glycanes, PTM |
| Import | **archive CHARMM-GUI (GROMACS)** | archives OpenMM Setup / maison | — |
| Champs de force | CHARMM36m, AMBER ff14SB/ff19SB (portages GROMACS) | Lipid21, Martini 3 | — |
| Protocole | EM → NVT → NPT → production, mdp générés | restraints graduels (type CHARMM-GUI), REST, extension | PLUMED, FEP, réplicas |
| Exécution | 1 cluster Slurm, 1 GPU par run | 3 clusters, choix auto, chaînage de jobs | multi-GPU, `-multidir` |
| Suivi | statut, log, énergie/T/P | live 3D, RMSD/Rg, ns/jour, ETA, alertes | analyses à la demande |
| Comptes | comptes locaux créés par un admin | projets partagés, rôles, quotas | SSO/LDAP de l'institut |
| IA | — | **serveur MCP**, jetons personnels | prompts/ressources riches |

---

## 4. Architecture

```mermaid
flowchart LR
  subgraph clients [Clients]
    UI["Navigateur<br/>React + Mol*"]
    AI["IA externe<br/>client MCP"]
  end
  subgraph srv [Serveur nanoflipper]
    API["API FastAPI<br/>REST + WebSocket"]
    MCP["Serveur MCP<br/>/mcp"]
    CORE["Cœur métier<br/>recettes, builder, protocoles"]
    WK["Workers<br/>soumission, suivi, parsing"]
    DB[("PostgreSQL")]
    RQ[("Redis")]
  end
  subgraph labo [Labo]
    S1["nrrf-hpc<br/>Slurm, 4 A40"]
    S2["rfhpc6<br/>Slurm, 4 A40"]
    S3["rfws<br/>Slurm, 2 A5000 + A5500"]
    FS[("Stockage des runs")]
  end
  UI --> API
  AI --> MCP
  API --> CORE
  MCP --> CORE
  CORE --> DB
  API --> RQ
  RQ --> WK
  WK -->|"SSH : sbatch, squeue, sacct"| S1
  WK -->|"SSH"| S2
  WK -->|"SSH"| S3
  S1 --> FS
  S2 --> FS
  S3 --> FS
  WK --> FS
```

**Principe « API-first »** : l'interface web, le serveur MCP (et plus tard une CLI) appellent la même couche de
services. Aucune logique métier dans le front ni dans le MCP : le MCP n'est qu'un adaptateur fin, ce qui le rend presque
gratuit à écrire une fois l'API faite.

### Stack proposée

| Couche | Choix | Pourquoi |
|---|---|---|
| Backend | **Python 3.12, FastAPI, Pydantic v2** | tout l'écosystème MD est en Python (MDAnalysis, OpenMM, PDBFixer, OpenFF, gemmi, panedr) ; Pydantic donne le schéma JSON des recettes gratuitement |
| Base | PostgreSQL + SQLAlchemy 2 + Alembic | relationnel classique, migrations |
| Tâches | Redis + arq (ou Celery) | soumission, sondage des jobs, parsing en arrière-plan |
| Exécution | adaptateur `ComputeBackend` : `SlurmSSHBackend` (asyncssh), `LocalBackend` (dev/CI), plus tard `SlurmRestBackend` (slurmrestd) | une interface, plusieurs cibles |
| Front | **React + TypeScript + Vite**, Mantine (ou shadcn/ui), TanStack Query | standard, bon écosystème de formulaires/wizards |
| 3D | **Mol\*** (molstar) | le visualiseur du PDB, lit PDB/mmCIF/GRO et les trajectoires XTC/TRR/DCD |
| Courbes | uPlot (séries longues) ou ECharts | rapide sur des centaines de milliers de points |
| Temps réel | WebSocket (ou SSE) | statut, métriques et frames poussés au navigateur |
| MCP | SDK MCP officiel Python (FastMCP), transport Streamable HTTP, monté dans FastAPI | même processus, mêmes services, même auth |
| Déploiement | Docker Compose derrière un reverse proxy HTTPS, réseau interne | à valider avec Rémi/Elsa |

### Modèle de données (première version)

- **User**, **ApiToken** (haché, scopé, révocable), **AuditLog**
- **Project** (membres, rôles owner/editor/viewer)
- **Structure** : fichiers d'entrée (upload, RCSB, AlphaFold, archive CHARMM-GUI)
- **SystemRecipe** : la recette versionnée (immuable une fois construite)
- **Build** : exécution du builder → artefacts (`.gro`, `topol.top`, `.itp`, `index.ndx`, rapport)
- **Simulation** : protocole (étapes EM/NVT/NPT/production) attaché à un Build
- **Job** : un job Slurm (cluster, id, GPU, état, chaînage, temps)
- **Artifact**, **Analysis** : fichiers produits et analyses

### Exemple de recette

```yaml
system:
  name: lysozyme-150mM
  components:
    - protein: { source: rcsb, id: 1AKI, chains: [A] }
  forcefield: charmm36m
  water: tip3p
  protonation: { method: propka, ph: 7.0 }
  box: { shape: dodecahedron, padding_nm: 1.2 }
  ions: { neutralize: true, salt: NaCl, concentration_M: 0.15 }
protocol:
  - { step: minimization, max_steps: 50000 }
  - { step: nvt, time_ns: 0.1, temperature_K: 310, restraints: backbone }
  - { step: npt, time_ns: 1.0, pressure_bar: 1.0, restraints: backbone }
  - { step: production, time_ns: 500, save_every_ps: 100 }
resources: { cluster: auto, gpus: 1, chunk_walltime: "24:00:00" }
```

Une membrane, plus tard, s'ajoute dans la même recette (`membrane: { lipids: { POPC: 0.7, CHOL: 0.3 }, orientation: ppm }`).

### Arborescence du dépôt

```
nanoflipper/
  backend/
    nanoflipper/
      recipes/      schémas Pydantic des recettes (le « contrat »)
      builder/      recette → étapes de construction
      protocols/    génération des .mdp
      compute/      slurm_ssh, local
      monitoring/   parsing log/edr/xtc, métriques
      api/          routes REST + WebSocket
      mcp/          outils MCP (adaptateur fin)
      db/           modèles, migrations
    tests/
  frontend/         React + Vite + Mol*
  reference-systems/ systèmes de test (voir §10)
  deploy/           docker-compose, reverse proxy
  docs/
```

---

## 5. Le builder

### Briques par étape

| Étape | Outils | Remarques |
|---|---|---|
| Récupérer la structure | RCSB, AlphaFold DB, upload ; **gemmi** pour lire | sélection de chaînes, hétéroatomes, altlocs |
| Réparer | **PDBFixer** (au registre, dans `openmm`) | atomes/résidus manquants, terminaisons |
| Protoner | PROPKA / pdb2pqr | pH choisi, choix manuels HIS/ASP/GLU dans l'UI |
| Topologie protéine | `gmx pdb2gmx` | CHARMM36m et portages AMBER |
| Ligands | **OpenFF (Sage) via Interchange**, GAFF2 via **acpype** ; CGenFF en option | CGenFF est sous licence (SilcsBio) : à vérifier |
| Solvant, ions | `gmx editconf` / `solvate` / `genion` | |
| Membranes tout-atome | **import CHARMM-GUI** d'abord ; puis packmol-memgen (Lipid21) ou `Modeller.addMembrane` d'OpenMM ; orientation PPM/OPM | c'est la partie la plus dure à faire soi-même |
| Gros grain | martinize2 + insane (Martini 3) | plus tard |

**À regarder avant de coder :** les *BioExcel Building Blocks* (biobb_gromacs, biobb_model, biobb_chemistry), qui
emballent déjà la plupart de ces étapes en Python ; *OpenMM Setup* pour l'ergonomie d'un assistant simple ; *MDsrv*
pour la visualisation de trajectoires dans le navigateur.

### Import CHARMM-GUI

Une archive CHARMM-GUI « GROMACS » contient `topol.top`, `toppar/`, `index.ndx`, la structure d'entrée et des
`stepN_*.mdp` (minimisation, équilibrations successives, production). La numérotation varie selon le module (Solution
Builder, Membrane Builder…) : l'import détecte les fichiers par motif, montre le système dans Mol\*, et lance le
protocole tel quel (ou modifié). C'est la fonctionnalité au meilleur rapport valeur/effort de tout le projet.

### Expérience utilisateur

- Un assistant en étapes (structure → nettoyage → protonation → environnement → boîte/ions → protocole → ressources),
  avec à droite un **Mol\* qui se met à jour à chaque étape** : la protéine, les résidus modifiés en surbrillance, le
  plan de la membrane, la boîte en fil de fer.
- **Estimations instantanées** côté navigateur, avant tout calcul : nombre d'atomes (≈ 100 atomes/nm³ de solvant),
  nombre d'ions, et ns/jour attendus sur A40 ou A5000 (d'après une table de benchmarks mesurée une fois pour toutes).
- La recette est **toujours visible et éditable en YAML** pour les utilisateurs avancés.
- Les étapes lourdes (packmol, ligands) partent en job Slurm (CPU) ; l'aperçu n'attend pas leur fin.

---

## 6. Exécution, machines et GPU

- **Soumission** : `sbatch --parsable` par SSH, script généré depuis un gabarit qui contient les lignes de
  `registre-labo env <machine> gromacs`. Suivi par `squeue` / `sacct`, arrêt par `scancel` — uniquement des jobs de l'app.
- **Sécurité des commandes** : aucune chaîne utilisateur n'entre dans un shell. Gabarits seulement, identifiants
  validés par liste blanche, `shlex.quote` partout.
- **Longs runs** : production découpée en tranches (`gmx mdrun -cpi state.cpt -maxh …`) chaînées par
  `--dependency=afterok` ; « prolonger » = `gmx convert-tpr -extend` + nouvelle tranche. Un run survit ainsi aux
  redémarrages et aux limites de temps.
- **GROMACS sur GPU** : `-nb gpu -pme gpu -bonded gpu -update gpu`, 1 GPU par run au départ.
- **Tableau de bord** : `sinfo`/`squeue` (GRES) et `registre-labo gpu` → carte par carte, qui l'occupe (y compris les
  jobs d'Elsa, de CryoPlug et des membres, en lecture seule), file d'attente, charge.
- **Placement** : « auto » choisit le cluster qui a une carte libre du type demandé ; ensuite c'est Slurm qui arbitre.
- **Quotas** : nombre maximal de GPU simultanés par utilisateur, géré par l'app.

---

## 7. Suivi et visualisation des simulations

- **Statut** : état Slurm, étape du protocole, ns simulés, **ns/jour et ETA** (lus dans `md.log`).
- **Courbes** : lecture incrémentale du `.edr` (panedr/pyedr) → énergie potentielle, T, P, densité, volume de boîte.
- **Structure** : RMSD, RMSF, rayon de giration calculés avec MDAnalysis sur des frames sous-échantillonnées.
- **3D en direct** : dernière frame extraite toutes les N minutes et affichée dans Mol\* ; lecture d'une trajectoire
  allégée (sans eau, ~1 frame/ns) pendant que le run tourne.
- **Alertes** : job en échec, avertissements LINCS, NaN, dérive de température → bandeau dans l'UI et e-mail.
- **Téléchargement** : la recette, les entrées, les sorties, et un script pour tout relancer à la main sans l'app.

---

## 8. Comptes et sécurité

- **v0.1** : comptes locaux créés par un administrateur (pas d'inscription publique), mots de passe argon2, session en
  cookie httpOnly. Plus tard : SSO/LDAP de l'institut (OIDC).
- **Rôles** : admin / utilisateur ; par projet : propriétaire / éditeur / lecteur.
- **Jetons d'API personnels** : hachés, révocables, avec portée (`lecture` ou `soumission`) — comme CryoPlug.
- **Journal d'audit** de toutes les actions, qu'elles viennent de l'UI ou d'une IA.
- Application uniquement sur le réseau interne (ou VPN), derrière HTTPS.
- **Décision clé à prendre** (§11, question 2) : qui soumet les jobs Slurm — un compte de service de l'app, ou le compte
  Unix de chaque utilisateur ?

---

## 9. Serveur MCP

Outils envisagés (chacun appelle la couche de services, rien de plus) :

| Outil | Rôle |
|---|---|
| `get_recipe_schema` | le schéma JSON des recettes, pour que l'IA sache ce qui est valide |
| `list_forcefields`, `list_machines` | options disponibles, GPU libres |
| `fetch_structure` | PDB / AlphaFold / upload |
| `validate_recipe` | vérification à blanc, avec explications et estimations (atomes, ns/jour) |
| `create_system`, `build_system` | créer et construire un système |
| `submit_simulation` | lancer un protocole sur des ressources |
| `get_status`, `get_metrics`, `get_log_tail` | suivre un run |
| `extend_simulation`, `cancel_simulation` | piloter un run |
| `run_analysis` | RMSD, RMSF, contacts… |

- Transport Streamable HTTP, authentification par jeton personnel (puis OAuth selon la spécification MCP).
- **Garde-fous** : portée du jeton, quotas GPU, `validate_recipe` avant tout `submit`, journal d'audit. Une IA qui
  lance des jobs GPU doit être bornée exactement comme un humain.
- Le schéma de recette est le contrat : l'IA produit des recettes, le serveur les valide. C'est ce qui rend le pilotage
  par IA fiable.

---

## 10. Feuille de route

Durées : ordre de grandeur pour une personne à temps plein, assistée par IA.

**Phase 0 — Cadrage et fondations (1 à 2 semaines)**
- Réponses aux questions du §11 ; rendez-vous avec Rémi et Elsa (hébergement, compte de soumission, stockage, registre).
- Squelette du dépôt, Docker Compose de dev (PostgreSQL, Redis), CI (lint, types, tests), comptes locaux, page avec Mol\*.
- `LocalBackend` qui lance GROMACS en local (conda-forge en CI uniquement, jamais sur les machines du labo).

**Phase 1 — Tranche verticale (3 à 5 semaines)** ← le jalon qui compte
- Upload/RCSB → recette protéine soluble → build (`pdb2gmx`, `solvate`, `genion`) → EM/NVT/NPT/production →
  `sbatch` sur **une** machine (rfhpc6 par exemple) → statut, log, courbe d'énergie, téléchargement.
- **Import CHARMM-GUI.**
- Livrable : le lysozyme en eau lancé depuis le navigateur, et une membrane CHARMM-GUI lancée telle quelle.

**Phase 2 — Suivi et visualisation (≈ 3 semaines)**
- Courbes complètes, ns/jour, ETA, 3D en direct, trajectoire allégée, alertes, prolonger/arrêter, chaînage de tranches.

**Phase 3 — Multi-machines et GPU (2 à 3 semaines)**
- Les trois clusters, tableau de bord GPU, placement auto, quotas, projets partagés.

**Phase 4 — API publique et MCP (≈ 2 semaines)**
- Jetons personnels, outils MCP, essais avec Claude sur des scénarios réels (« monte et lance le lysozyme à 150 mM
  pendant 100 ns sur une A40 libre »). Peu coûteux si l'API est propre : peut être avancé.

**Phase 5 — Builder avancé (continu)**
- Ligands (OpenFF/GAFF2) → membranes natives (packmol-memgen / OpenMM, orientation PPM) → Martini → le reste.

**Phase 6 — Analyses, partage, reproductibilité**
- Analyses à la demande, figures exportables, export complet d'un projet (recette + entrées + scripts).

Phases 0 à 3 : environ **3 mois** pour un outil utile au quotidien.

### Systèmes de référence (tests de non-régression)

Chaque modification du builder est vérifiée sur une petite collection de systèmes : `grompp` sans avertissement, EM qui
converge, 100 ps de NVT stables en température.

- Lysozyme en eau (1AKI, le tutoriel GROMACS classique)
- T4 lysozyme L99A + benzène (181L) quand les ligands arrivent
- Une bicouche POPC seule, puis une protéine membranaire issue de CHARMM-GUI

---

## 11. Risques

| Risque | Effet | Parade |
|---|---|---|
| Périmètre du builder | rien ne tourne avant des mois | tranche verticale d'abord, import CHARMM-GUI |
| Erreurs scientifiques silencieuses | simulations fausses mais « qui tournent » | valeurs par défaut issues de la littérature, avertissements `grompp` affichés, systèmes de référence en CI |
| Règles du labo | app refusée ou conflits de GPU | Slurm + registre dès la phase 1, validation avec Rémi/Elsa en phase 0 |
| Sécurité | une app web qui lance des commandes sur les serveurs | gabarits sans interpolation, jetons scopés, réseau interne, audit |
| Volume de données | trajectoires de 10–100 Go par run | les fichiers restent sur le stockage du labo ; l'app ne garde que métadonnées et extraits |
| Licences | CGenFF, certains champs de force | outils libres par défaut, options sous licence clairement signalées |
| Maintenance | une seule personne connaît le code | tests, docs, code simple, conventions communes avec CryoPlug |

---

## 12. Questions à trancher avant de coder

1. **Quels systèmes en priorité ?** Protéine soluble ± ligand, protéine membranaire tout-atome, gros grain Martini ?
   (Cela fixe l'ordre de la phase 5, et peut-être de la phase 1.)
2. **Qui soumet les jobs Slurm ?** Un compte de service de l'app (simple, comme CryoPlug semble le faire) ou le compte
   Unix de chaque utilisateur (traçabilité Slurm, mais clés SSH par personne) ?
3. **Où tourne l'app et où vivent les fichiers ?** Quel serveur, Docker autorisé ? Un stockage visible des trois
   machines (`/srv/data` ?) ou un dossier par machine ?
4. **GROMACS est-il au registre** (version, build CUDA) ? Sinon, demande à Elsa.
5. **Qui sont les utilisateurs ?** Le labo seulement (combien de personnes ?) ou aussi des collaborateurs extérieurs ?
6. **Lien avec Elsa et CryoPlug** : mutualiser l'authentification et les jetons ? Elsa doit-elle piloter nanoflipper
   par MCP ?
7. **Moteurs** : GROMACS seul au départ (recommandé), OpenMM ensuite ?
