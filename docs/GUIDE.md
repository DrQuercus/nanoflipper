# Guide d'utilisation

nanoflipper lance et suit des simulations GROMACS sur les machines du labo, depuis le navigateur. L'interface est en
anglais ; ce guide suit ses libellés.

## Se connecter

nanoflipper utilise le compte CryoPlug : se connecter à CryoPlug, puis ouvrir nanoflipper sous le même nom d'hôte.
Il n'y a pas de mot de passe propre à nanoflipper.

## Projets

Un **projet** regroupe des simulations et correspond à un dossier sur le stockage partagé. Son propriétaire peut le
partager avec des membres (« Edit », champ *Shared with*, noms de compte CryoPlug) : ils voient le projet, y ajoutent et
y lancent des simulations. Les autres ne le voient pas.

« Remove » retire un projet ou une simulation de nanoflipper **sans rien supprimer du disque**. Le numéro d'un projet
retiré n'est jamais redonné : le projet suivant prend un nouveau numéro et un nouveau dossier, et ne touche pas à ce
que l'ancien a laissé.

« Export », sur la page d'un projet, le télécharge en entier dans un zip : pour chaque simulation, build et analyse,
ses entrées, le script qui a tourné, ses journaux, ses énergies et ses résultats, **sans les trajectoires ni les
points de reprise** ; et un fichier `project.json` qui dit ce qu'est chacun (recette d'un build, étapes, réplica de
quoi, analyse de quoi). C'est ce qu'il faut pour archiver un travail ou le joindre à un article.

## Lancer une simulation

Une simulation part d'un dossier d'entrées GROMACS : une structure, une topologie, souvent un index, et un fichier
`.mdp` par étape.

1. Dans le projet, « New simulation ».
2. Donner les entrées, au choix :
   - **« Upload an archive… »** : déposer l'archive `.tgz` de CHARMM-GUI (ou un `.zip`). Elle est décompactée dans le
     projet et son dossier `gromacs/` est ouvert.
   - **parcourir le serveur** : les dossiers autorisés par l'administrateur, et ceux de ses propres projets.
3. Vérifier ce qui a été reconnu : structure de départ, topologie, index, et les étapes dans leur ordre. Décocher une
   étape la retire. Pour une archive CHARMM-GUI, le `-maxwarn` de son README est repris.
4. Régler la **durée de la dernière étape** (la production), en nanosecondes.
5. Choisir où elle tourne : une lane (une machine), ou « Automatic » pour celle qui a de la place ; le nombre de GPU
   et de threads ; la limite de temps de chaque job.
6. **« How mdrun uses the machine »** (facultatif) : ce qui tourne sur le GPU et comment les threads sont partagés.
   « As the lane is set » garde le réglage de l'administrateur ; les autres choix (tout sur le GPU, intégration sur le
   CPU, PME sur le CPU…) sont décrits un par un, avec les options de `mdrun` qu'ils donnent. Un réglage choisi à la
   main n'est pas mesuré : « Benchmark », sur la page de la simulation, dit lequel est le plus rapide pour elle.
7. « Create and queue ».

Chaque étape part de la structure écrite par la précédente. Le dossier d'entrées est **copié** dans la simulation :
l'original n'est pas modifié.

## Suivre une simulation

La page d'une simulation montre :

- **l'avancement** : part du total, étape en cours, vitesse en ns/jour, temps restant estimé ;
- **Steps** : chaque étape, son état, sa durée et sa vitesse ;
- **Curves** : température, pression, énergie potentielle, densité, dimensions de la boîte ; « More » ajoute n'importe
  quel autre terme du fichier d'énergie. Survoler une courbe donne la valeur ; « Table » donne les nombres et un export
  CSV ; « SVG » enregistre la figure telle qu'elle est dessinée, avec son titre et sa légende, pour un rapport ou une
  diapositive. Les longues séries sont affichées en moyennes par blocs ;
- **Log** : la sortie de grompp et de mdrun ;
- **Files** : les fichiers du dossier, à ouvrir ou télécharger un par un, ou tous ensemble en un zip (sans les
  trajectoires par défaut) ;
- **3D view** : le système en 3D, ses structures, les films de ses étapes et le direct (voir [La vue 3D](#la-vue-3d)).

## La vue 3D

L'onglet **3D view** d'une simulation montre le système avec Mol\* ; le bouton plein écran ou « Open in a new tab »
l'ouvre seul dans la page. En haut, trois modes :

- **Structure** : les structures du dossier (de départ, construite, fin de chaque étape, dernier point de reprise de
  l'étape en cours). « Latest » suit la simulation : la vue se recharge quand un nouveau point de reprise est écrit
  (vérifié toutes les 20 s).
- **Film** : le film de chaque étape terminée, fait par le job à la fin de l'étape. Il est sans l'eau, les
  molécules entières, centré sur les phosphates des lipides (une bicouche reste d'un seul tenant), sinon sur la
  protéine. Il garde 300 images au plus, prises à intervalles réguliers dans la trajectoire ; pour un gros système,
  moins, pour tenir dans la mémoire du navigateur (6 millions de positions au plus, environ 72 Mo), et 25 au moins.
  Lecture, image par image, vitesse (2 à 30 images par seconde), boucle ; le temps simulé de chaque image est affiché.
- **Live** (semi-direct) : pendant une étape, le job ajoute une image à un film « live » à chaque point de reprise
  de mdrun (toutes les 5 minutes) ; la vue le relit toutes les 30 s et se place sur la dernière image. Au-delà de 300
  images, une sur deux est gardée. Ce film disparaît quand celui de l'étape est fait.

**Avec la topologie.** À sa première étape, le job demande à grompp la topologie complète, tous les includes en place
(`topol.processed.top`). La vue en tire les vraies liaisons, les charges partielles et les types de billes Martini.
À défaut, elle lit `topol.top` et ses includes s'ils sont dans le dossier (une archive CHARMM-GUI les y met ; les
fichiers du champ de force installé avec GROMACS ne sont pas sur le serveur). Sans topologie, Mol\* devine les
liaisons d'après les distances et il n'y a pas de charges : le bandeau en haut à gauche le dit. Une simulation lancée
avant cette version n'a ni topologie complète ni films ; ses structures restent visibles.

**Les molécules** sont rangées par sorte : protéine, acides nucléiques, lipides, stérols, autres molécules (ligands,
sucres, cofacteurs), ions, eau (masquée par défaut, case « Water »). Chaque carte a son œil (montrer, cacher), sa
représentation, sa couleur et son opacité :

| Représentation | |
|---|---|
| Cartoon, Backbone | protéines et acides nucléiques, y compris le squelette Martini (billes BB) |
| Sticks, Ball and stick, Spheres, Lines, Points | atomes ; Spheres = rayons de van der Waals |
| Beads and bonds, Beads | Martini : billes à leur taille (R, S, T : 0,235, 0,205 et 0,17 nm, la moitié du σ de Lennard-Jones de chaque taille, Souza et al. 2021, [doi:10.1038/s41592-021-01098-3](https://doi.org/10.1038/s41592-021-01098-3) ; une convention de dessin, pas un volume) |
| Molecular surface, Smooth surface | surface moléculaire (exclue du solvant, sonde de 1,4 Å) ; surface gaussienne, plus rapide à calculer |

| Couleur | |
|---|---|
| Element | carbones d'une couleur propre à chaque sorte de molécule |
| Ion | les ions par leur nom de résidu (Na+, CLA… que Mol\* lit mal comme azote ou carbone) |
| Secondary structure, Chain, Rainbow, Residue name | |
| Hydrophobicity | ΔG de transfert de l'eau à l'interface d'une bicouche de POPC, échelle de Wimley et White ([doi:10.1038/nsb1096-842](https://doi.org/10.1038/nsb1096-842)), de −1,85 (Trp) à +2,02 kcal/mol (Glu⁻) |
| Hydrophobicity (octanol) | ΔG de transfert de l'eau à l'octanol, Wimley, Creamer et White ([doi:10.1021/bi9600153](https://doi.org/10.1021/bi9600153)), de −2,09 à +3,64 kcal/mol |
| Charge of residues | d'après le nom du résidu, qui dit l'état de protonation choisi (AMBER, CHARMM, GROMOS, OPLS-AA) : Arg, Lys, His doublement protonée positifs ; Asp, Glu, Cys déprotonée (CYM) négatifs ; formes neutres (ASH, GLH, LYN, HID…) neutres ; HIS seul ne dit pas sa forme |
| Partial charges | la charge de chaque atome dans la topologie (le champ de force), de −1 à +1 e, au-delà couleur pleine |
| Martini bead type | la classe de chaque bille Martini 3 (Q, P, N, C, X, W, D), les Q par le signe de leur charge |
| Illustration, Uniform | une couleur plate, au choix |

Une légende, repliable, dit ce que chaque couleur montre et d'où vient l'échelle.

**Les styles prêts à l'emploi** (« Look ») : vue d'ensemble, surface hydrophobe de la protéine (la membrane en
transparence), charges, membrane compacte (lipides en sphères), tous les atomes, illustration (sphères, contours et
ombres). La scène : fond (auto, blanc, noir), contours, ombres.

**Outils** : Side et Top orientent la vue, Reset recadre, l'appareil photo enregistre une image PNG deux fois plus
fine que l'écran, plein écran, panneau. Clavier : espace (lecture), ← → (image), S, T, R, F (plein écran), P
(panneau). Le survol d'un atome donne son résidu, son numéro (pour les lipides, les ions et l'eau, son rang dans le
système, `#12`, la topologie les numérotant molécule par molécule), l'atome, le type de bille et la charge.

## Arrêter, reprendre, prolonger

- **Stop** arrête proprement : GROMACS écrit un point de reprise.
- **Continue** relance une simulation arrêtée ou en échec : les étapes finies sont sautées, l'étape interrompue
  reprend à son point de reprise.
- **Les longues simulations se découpent seules.** Chaque job s'arrête de lui-même un peu avant la limite de temps
  de sa lane, et le suivant prend le relais. Le compteur « Launches » monte : c'est normal.
- **Extend** fait durer plus longtemps la dernière étape d'une simulation terminée ; elle repart de son dernier point
  de reprise et ses fichiers s'allongent.

Un job annulé à la main sur la machine (`scancel`) n'est pas relancé tout seul.

## Répéter : les réplicas

Une seule trajectoire ne dit pas ce qui est reproductible. **« Replicas »**, sur la page d'une simulation, en crée
des copies : mêmes entrées, mêmes étapes, chacune dans son dossier, et lancées si la case est cochée.

- Ce qui les rend indépendantes, ce sont les vitesses que GROMACS tire au départ (`gen_vel = yes`). Si un `.mdp`
  fixe une graine (`gen_seed`, `ld_seed`), elle est remise à −1 dans les copies, et c'est dit ; le fichier d'origine
  est gardé en `.orig`. Si aucune étape ne tire de vitesses, les réplicas partiraient du même état : c'est signalé.
- Un réplica repart des **entrées**, jamais des résultats : on peut en demander que la simulation soit finie, en
  cours ou pas encore lancée. Si elle a été prolongée, ses réplicas ont sa nouvelle durée.
- La page de chaque membre de la famille liste les autres (« Replicas », « Replica of »).
- L'onglet **Replicas** les **compare** sur la dernière étape de dynamique (la production) : l'état de chacun, les
  nombres de sa dernière analyse, et en pied de tableau la **moyenne entre réplicas ± l'erreur standard** (l'écart-type
  est dans l'infobulle), dès que deux réplicas au moins sont analysés : une seule valeur est celle d'un réplica, pas
  une moyenne entre réplicas. Les courbes de tous sont superposées, chaque réplica gardant sa couleur d'un graphique à
  l'autre (huit courbes au plus ; au-delà, le tableau reste complet). « Analyse them all » lance l'analyse de cette
  étape pour tous ceux qui l'ont commencée. Une différence plus petite que cet écart n'est pas un effet.

## Analyser une trajectoire

**« Analyse »**, sur la page d'une simulation dont une étape de dynamique a commencé, lance un job court sans GPU.
Il lit la trajectoire de la dernière étape qui en a une, là où elle en est : une simulation en cours s'analyse aussi,
et on relance l'analyse plus tard pour la suite.

L'onglet **Results** de l'analyse donne, selon ce que le système contient :

| Courbe | Ce qu'elle dit |
|---|---|
| RMSD du squelette (et des ligands) | l'écart à la structure de départ, après alignement sur le squelette |
| Fluctuation par résidu (RMSF) | les régions mobiles ; les résidus les plus mobiles sont nommés |
| Rayon de giration | la compacité de la protéine |
| Densité à travers la bicouche | phosphates, eau, protéine le long de z ; **l'épaisseur** est la distance entre les deux pics de phosphates |
| Aire par phospholipide | l'aire de la boîte divisée par les phospholipides d'un feuillet : une protéine ou du cholestérol dans la bicouche sont comptés avec eux |

Chaque nombre est donné sur l'ensemble et sur la seconde moitié de la trajectoire. L'onglet **Film** rejoue la
trajectoire dans la vue 3D, sans l'eau, molécules entières et centrées (250 images au plus). Les fichiers
(`results/*.xvg`, `film.xtc`) se téléchargent depuis l'onglet Files.

## Aller plus vite

Quatre leviers, du moins coûteux au plus engageant. Ils se cumulent.

**1. Mesurer les réglages de GROMACS : « Benchmark ».** Sur la page d'une simulation dont la dynamique a commencé, le
bouton lance un job de quelques minutes qui fait tourner la même étape sous plusieurs réglages de `mdrun`, avec les
threads et le GPU de la simulation : tout sur le GPU, l'intégration ou les liaisons sur le CPU, moins de threads,
et deux ou quatre simulations **côte à côte** sur la même carte. La page donne les ns/jour de chacun et le rapport à
ce qui tourne aujourd'hui. « Use » garde un réglage pour la simulation (et, si l'on veut, ses réplicas sur la même
machine) : il s'applique à son prochain job. Un écart de moins de 3 % n'est pas présenté comme un gain : deux mesures
du même réglage diffèrent d'autant. Un réglage que la machine refuse échoue seul, avec le message de GROMACS.

**2. Un pas de temps de 4 fs.** Dans les builders tout-atome, « Time step of the production » : 4 fs au lieu de 2. La
masse de chaque hydrogène des molécules est triplée, prise à l'atome qui le porte ; l'eau n'est pas modifiée et la
masse totale est la même. Les hydrogènes, plus lents, supportent le pas plus long. Seule la production passe à 4 fs ;
l'équilibration garde ses pas de 1 et 2 fs. Mesuré ici sur une petite protéine dans l'eau : 68 ns/jour contre 33,
température et densité inchangées. À savoir :

- les propriétés d'équilibre sont conservées, mais les mouvements sont légèrement ralentis : à éviter pour mesurer
  une cinétique ou une diffusion ;
- **en membrane**, GROMACS avertit que les doubles liaisons des queues lipidiques vibrent vite pour 4 fs (cinq pas
  par période). La production accepte cet avertissement, et lui seul : c'est écrit en tête de son `.mdp`. Pour un
  travail fin sur les lipides eux-mêmes, garder 2 fs ;
- la validation faite ici porte sur des runs courts : comparer une fois 2 fs et 4 fs sur votre système (réplicas,
  puis onglet Replicas) avant d'en faire la règle.

**3. Une boîte en octaèdre tronqué**, pour les scènes **sans membrane** : « Shape of the box ». Les molécules restent
aussi loin de leurs images périodiques que dans le cube, avec un quart d'eau en moins, donc un calcul d'autant plus
rapide. La construction tourne l'ensemble de la scène pour l'ajuster à la boîte : les molécules gardent leur
arrangement entre elles, pas leur orientation dans l'espace. (« Protein in water » propose déjà le dodécaèdre.)

**4. Plusieurs simulations par carte.** Un petit système n'occupe pas toute une A40 : le benchmark dit ce que
rapportent deux ou quatre simulations côte à côte (« Most in total »). Si le gain est net, l'administrateur peut
ouvrir une lane qui partage les cartes (voir la mise en service) : les réplicas s'y lancent à plusieurs par GPU.

## Construire un système

« Build a system », dans un projet, propose trois builders.

| Builder | Ce qu'il construit | Il faut |
|---|---|---|
| **All-atom scene** (l'éditeur 3D) | des protéines et des petites molécules placées librement, avec ou sans bicouche, dans l'eau avec ions, tout-atome (AMBER, Lipid21, GAFF2) | des PDB, ou des codes PDB ou OPM ; des SDF ou MOL2 pour les petites molécules |
| **Protein in water** | une protéine soluble dans une boîte d'eau avec ions, tout-atome | le PDB de la protéine |
| **Martini 3 membrane** | une bicouche gros grain dans l'eau, avec ou sans protéine | la composition en lipides ; le PDB d'une protéine orientée selon z (OPM) si l'on en veut une |

### L'éditeur de scène tout-atome

On compose le système comme on le voit : ce qui est dessiné est ce qui sera construit, atome pour atome.

Le panneau de droite suit six étapes, chacune avec ce qu'elle contient affiché à côté de son titre (on lit les choix
sans l'ouvrir). Chaque réglage porte sa description : la première phrase, et « more » pour le reste.

1. **Molecules.** « Add files » (ou déposer des fichiers sur la scène), ou un code à quatre caractères — **OPM** pour
   une protéine membranaire déjà orientée, **PDB** sinon. D'un fichier PDB de protéine, seule la protéine est gardée :
   eau, ligands, ions et sucres sont écartés, et listés sous la molécule. Les hydrogènes sont reconstruits, les ponts
   disulfure trouvés ; là où des résidus manquent, la chaîne est coupée (c'est dit aussi). Pour **placer** : cliquer
   une molécule, puis tirer une flèche pour la déplacer, ou passer sur « Turn » et tirer un anneau pour la tourner.
   Les nombres (position en nm, rotation en degrés) se règlent aussi à la main. Au clavier, dans la scène : flèches et
   Page ↑/↓ pour déplacer, G et R pour changer d'outil, D pour dupliquer, Suppr pour enlever, F pour recadrer.
2. **Membrane.** La bicouche est le plan z = 0. Une protéine venue d'OPM s'y trouve déjà. Pour une autre, **« Insert
   in the bilayer »** cherche sa ceinture hydrophobe et la met en place (à quelques degrés près : vérifier, ajuster ;
   la couleur « hydrophobic and charged » aide). Une protéine soluble est posée dans l'eau, au-dessus. La composition
   se choisit de deux façons : partir d'une **membrane connue** (voir plus bas), ou composer chaque feuillet à la
   main — « Add a lipid » ouvre une recherche parmi les lipides disponibles.
3. **Box and water.** La boîte suit les molécules : carrée dans le plan de la membrane, cubique dans l'eau seule (ou
   en octaèdre tronqué, plus économe), avec la marge et l'épaisseur d'eau demandées. On peut aussi fixer sa taille en
   x et y. Une bicouche seule se construit en donnant sa taille.
4. **Force field, water and ions.** ff14SB ou ff19SB ; eau TIP3P, OPC ou OPC3 ; rayon de coupure ; sel et cation.
5. **Simulation protocol.** Température, pression, durées, pas de temps de la production (2 ou 4 fs, voir « Aller
   plus vite »), thermostat et barostat de la production, pas d'écriture de la trajectoire, graine des vitesses.
6. **Check and build.** L'estimation (lipides par feuillet, charge de la bicouche, eau, ions, atomes), ce que le
   serveur dit de la recette, les étapes du build, puis le titre, la lane et le nombre de threads.

#### Membranes connues

« Start from a known membrane » remplit les deux feuillets. Avant de la prendre, la fiche dit **ce qui a été mesuré**
et dans quel article, **le modèle construit** (chaque lipide avec ce qu'il représente), et **ce que le modèle remplace
ou laisse de côté** : les champs de force ne contiennent pas tous les lipides d'une cellule (pas de cardiolipine, de
lysyl-PG, de phosphatidylinositol, de glycolipides, de chaînes ramifiées ou cyclopropane, de plasmalogènes dans
Lipid21 ni dans Martini 3.0.0). Une membrane connue est donc un **modèle**, et la distance entre les deux est écrite.
Les feuillets restent modifiables ; dès qu'on les change, la recette ne porte plus le nom de la membrane.

D'après les articles lus en texte intégral dans PubMed Central :

| Membrane | Mesure | Modèle | Source |
|---|---|---|---|
| *E. coli*, membrane interne (croissance exponentielle) | PE 79, PG 18, cardiolipine 4 mol % des phospholipides (cellules entières) ; PE 61 ± 3 % dans la membrane interne seule | POPE 79 : POPG 26 (chaque cardiolipine comptée comme deux PG) | Romantsov et al. 2009, tableau 1, [doi:10.1016/j.bbamem.2009.06.010](https://doi.org/10.1016/j.bbamem.2009.06.010) ; Bogdanov et al. 2020, [doi:10.1126/sciadv.aaz6333](https://doi.org/10.1126/sciadv.aaz6333) |
| *B. subtilis*, phospholipides (approximatif) | PG environ deux tiers, PE 21-31 %, cardiolipine 3-6 %, lysyl-PG 1,1-2,5 % (LB, 28 °C, 24 h) ; environ 30 % des lipides sont des glucolipides ; 90 % des acides gras sont ramifiés | POPG 76 : POPE 26 | Bernat et al. 2016, [doi:10.1007/s11274-016-2126-0](https://doi.org/10.1007/s11274-016-2126-0) ; Willdigg et Helmann 2021, [doi:10.3389/fmolb.2021.634438](https://doi.org/10.3389/fmolb.2021.634438) ; Kingston et al. 2011, [doi:10.1111/j.1365-2958.2011.07679.x](https://doi.org/10.1111/j.1365-2958.2011.07679.x) |
| Érythrocyte humain, membrane plasmique (asymétrique) | les espèces représentatives de chaque feuillet, en mol % ; cholestérol environ 40 mol % | neuf lipides dehors (PC, sphingomyélines, PS), huit dedans (PS, PE, PC), cholestérol à 40 mol % de chaque feuillet | Lorent et al. 2020, tableau 1, [doi:10.1038/s41589-020-0529-6](https://doi.org/10.1038/s41589-020-0529-6) |
| POPC ; POPC + 30 mol % de cholestérol | membranes modèles : des compositions par définition, pas des mesures | | |

Trois précisions honnêtes. Pour *B. subtilis*, le modèle ne porte que les phospholipides et des chaînes
palmitoyl-oléoyl à la place des chaînes ramifiées : c'est une approximation grossière, et la composition varie
beaucoup avec la souche, le milieu et l'âge de la culture. Pour l'érythrocyte, un correctif des auteurs a été publié
([doi:10.1038/s41589-020-0564-3](https://doi.org/10.1038/s41589-020-0564-3)) dont le contenu n'a pas pu être lu :
vérifier l'article publié avant de s'appuyer sur une valeur isolée. Enfin, ne sont **pas proposées** les membranes dont
les lipides qui les définissent ne peuvent pas être construits ou dont la composition n'a pas été trouvée dans un
article lisible en entier : *S. aureus* (lysyl-PG 11-22 % et chaînes ramifiées, Mishra et al. 2014,
[doi:10.1371/journal.pone.0107426](https://doi.org/10.1371/journal.pone.0107426) : le modèle serait du POPG seul),
*P. aeruginosa*, la membrane plasmique de la levure, la membrane interne des mitochondries, le réticulum. La liste et
les raisons sont dans l'éditeur (« Membranes that are not offered, and why »).

#### Lipides et stérols

La recherche de « Add a lipid » porte sur le nom, les chaînes (« 18:1 », « oleoyl »), la tête (« PE ») ou la
classe ; chaque lipide est donné avec ses chaînes, sa charge, et le nombre de molécules que la boîte en contiendra.
En tout-atome, ce sont les **257 lipides** que PACKMOL-Memgen sait placer : avec Lipid21, les têtes PA, PC, PE, PG et
PS sur deux chaînes parmi sept (12:0, 14:0, 16:0, 18:0, 18:1, 20:4, 22:6), sept sphingomyélines et le cholestérol ;
plus **quatre stérols** (ergostérol, sitostérol, stigmastérol, campestérol) dont les paramètres viennent de Lipid_ext,
une extension bêta livrée avec PACKMOL-Memgen : ils sont marqués **expérimentaux** partout, et l'éditeur prévient
avant le build. En Martini, ce sont les lipides du fichier installé par le labo, avec la description de leurs auteurs.

Un lipide trop rare pour la boîte n'aura aucune molécule (l'outil arrondit : sous une demi-molécule, zéro) :
l'éditeur compte, et prévient.

#### Avant de construire

À l'étape 6, le serveur relit la recette et dit ce qu'il faut en savoir, sans rien créer :

- un **avertissement** (orange) pour un choix que la science déconseille ou qui peut gâcher le build : ff19SB avec
  l'eau TIP3P (ses auteurs recommandent OPC, Tian et al. 2020,
  [doi:10.1021/acs.jctc.9b00591](https://doi.org/10.1021/acs.jctc.9b00591)) ; une bicouche dans une autre eau que
  TIP3P ou avec un autre rayon de coupure que 1,0 nm, les conditions dans lesquelles Lipid21 a été validé (Dickson et
  al. 2022, [doi:10.1021/acs.jctc.1c01217](https://doi.org/10.1021/acs.jctc.1c01217)) ; un stérol expérimental ; un
  lipide sans molécule ; une boîte trop petite pour le rayon de coupure ;
- une **note** (bleue) pour une conséquence à garder en tête : membrane connue et ses approximations, 4 fs avec une
  bicouche, graine fixée, octaèdre.

Avec un avertissement, le premier clic sur « Build » le montre et le bouton devient « Build anyway » : rien n'est
lancé sans qu'il ait été vu.

Pendant le build, PACKMOL atteint presque toujours sa limite de tours avant un empaquetage parfait d'une bicouche ;
la page du build dit alors **combien de paires d'atomes commencent à moins de 1 Å**. La minimisation et les
équilibrations sous contraintes les écartent. Le réglage « Effort of the packing » échange du temps contre de la
propreté ; sur une petite bicouche d'essai (POPC et ergostérol 4:1, 4,5 nm, 15 886 atomes, machine partagée de 4
cœurs) :

| Effort | Tours | Durée | Paires d'atomes à moins de 1 Å |
|---|---|---|---|
| fast | 10 et 30 | 2,5 min | 48 |
| standard (celui de PACKMOL-Memgen) | 20 et 100 | 8 min | 22 |
| thorough | 50 et 200 | 17 min | 3 |

Le build se termine par deux vérifications : `grompp` relit le système contre sa topologie, puis GROMACS **calcule
les forces une fois**. Une force infinie veut dire que des atomes sont l'un sur l'autre : aucune minimisation ne peut
partir de là, et le build s'arrête en le disant plutôt que de rendre un système inutilisable. C'est arrivé sur un
essai réel — la membrane d'érythrocyte (quatorze espèces de lipides, 40 % de cholestérol) empaquetée en « fast »
gardait des atomes à 0,09 Å. La même, empaquetée en « standard », passe la vérification (atomes les plus proches à
0,21 Å) et a été simulée jusqu'à la production : prendre « standard » ou « thorough » pour une bicouche aussi chargée.

Le build enchaîne tleap (hydrogènes), packmol-memgen (bicouche et eau : **de quelques minutes à plus d'une heure**
pour une grande membrane), tleap (ions, topologie), la conversion vers GROMACS et une vérification par `grompp`. Les
tailles affichées sont celles attendues **après équilibration**, à quelques pour cent près : la boîte sort plus grande
de la construction (les lipides et l'eau sont posés avec du jeu) et se resserre dans les premières centaines de
picosecondes. Sur un essai (rhodopsine dans POPC et cholestérol, 59 000 atomes), la boîte passe de 8,8 à 8,0 nm de
côté en 100 ps pendant que la densité monte de 780 à 975 kg/m³ : ne pas raccourcir les équilibrations.

Le protocole écrit avec le système relâche les contraintes pas à pas, comme celui de CHARMM-GUI : minimisation, puis
six équilibrations pour une membrane (trois à 1 fs, d'abord à volume constant, puis trois à 2 fs), trois dans l'eau,
puis la production. Sur la page d'un build, **« Edit a copy of the scene »** rouvre la scène pour la modifier et
reconstruire.

#### Petites molécules

Un ligand s'ajoute comme une protéine, par son fichier : **SDF** ou **MOL2** de préférence, PDB sinon. Il doit porter
**tous ses hydrogènes**, dans l'état de protonation voulu (au plus 250 atomes ; H, C, N, O, F, P, S, Cl, Br, I).
antechamber lui donne des paramètres GAFF2 et des charges AM1-BCC pendant le build (une étape de plus, de quelques
secondes à quelques minutes par molécule).

- **Sa charge nette** est lue dans le fichier (charges formelles d'un SDF) et se corrige dans le panneau de la
  molécule (« Net charge »). Une charge fausse fait échouer antechamber : c'est la première chose à vérifier.
- **Attaché à une protéine** : si le fichier du ligand est dans le même repère que celui de la protéine (le ligand
  extrait du même complexe, par exemple), le champ « Follows » le place dans son site et il **suit la protéine** quand on la
  déplace ou la tourne. Détaché, il se place librement, dans l'eau ou dans la membrane.
- Pendant les équilibrations, ses atomes lourds sont retenus avec les chaînes latérales, puis relâchés.

Ne sont pas pris en charge : ligands covalents, ions métalliques et cofacteurs à métal, sucres liés, acides
nucléiques.

#### États de protonation et bouts de chaîne

Dans le panneau d'une protéine :

- **« States by pKa »** estime le pKa de chaque résidu titrable (PROPKA) et nomme les résidus selon le pH donné :
  Asp et Glu protonés (ASH, GLH), histidines doublement protonées (HIP), lysines et cystéines déprotonées (LYN, CYM).
  Les changements sont listés. C'est une estimation empirique : la relire pour les résidus qui comptent (site actif,
  résidus enfouis dans la membrane).
- **« Close the cut ends »** pose une coiffe neutre (ACE, NME) aux bouts laissés par des résidus manquants, à la place
  d'extrémités chargées qui n'existent pas dans la vraie protéine. Les vrais N- et C-terminaux restent chargés.

Limites : champs de force AMBER seulement (pour CHARMM36, construire dans CHARMM-GUI et importer l'archive) ; sans
« States by pKa », les histidines prennent l'état que leur nom donne (HIS devient HIE) ; les résidus manquants ne sont
pas reconstruits.

### Les deux assistants

L'assistant montre la molécule en 3D, ce qui sera gardé et écarté du fichier (l'eau, les ligands), puis une esquisse
et une **estimation** du système qui suivent chaque réglage. Le nombre réel de particules est donné par le build.
Chaque réglage est décrit, et le serveur relit la recette au fil de l'eau comme dans l'éditeur de scène.

- **Protein in water** : champ de force et eau de GROMACS, forme de la boîte, ions, puis le protocole — température,
  pression, durées, pas de temps, thermostat et barostat de la production, pas d'écriture de la trajectoire, graine.
- **Martini 3 membrane** : membrane connue ou feuillets composés à la main, aire par lipide de la grille de départ
  (`insane -a`), taille de la boîte, sel ; pour la protéine, le **réseau élastique** (activé, constante de force,
  distances minimale et maximale — sans lui, Martini ne tient pas le repliement), les extrémités neutres ; pour le
  protocole, le pas de temps de la production (20 fs, ou 10 fs en repli), le pas d'écriture et la graine.

« Build » lance un job court, sans GPU. Sa page montre ses étapes ; une fois terminé, l'onglet 3D montre le système et
**« New simulation from this system »** ouvre la création d'une simulation sur les entrées qu'il a écrites, protocole
compris (minimisation, équilibrations, production).

Un système construit ailleurs (CHARMM-GUI, par exemple pour le champ de force CHARMM36) s'importe depuis la page du
projet.

## Ressources

La page **Resources** montre chaque lane : ce que nanoflipper y fait tourner, les cartes graphiques de la machine
(charge, mémoire, qui s'en sert), et la file Slurm de la machine, jobs des autres compris. En dessous, la file de
nanoflipper.

Tous les jobs tournent sous un même compte de service : le nombre de simulations simultanées par personne est limité
par nanoflipper (`[quotas] max_running_per_user`).

## Piloter par une IA

La page **AI agents** donne l'adresse et la commande pour brancher un agent (Elsa, Claude Code…) par MCP, avec un
jeton d'API CryoPlug. L'agent agit avec les droits de la personne qui a créé le jeton. Il peut regarder, construire
(scènes, ligands et états de protonation compris), lancer, analyser, répéter, arrêter et prolonger ; il ne peut rien
supprimer ni exécuter de commande.

## Être prévenu

Si l'administrateur a branché un webhook (`[notify]`), le salon de messagerie du labo reçoit une ligne quand un job
se termine, échoue, ou est arrêté par sa machine, avec le lien vers sa page. Un job que l'on arrête soi-même n'est
pas annoncé.

## Où sont les fichiers

```
<projects_root>/P1/                 le projet
    imports/<archive>/              les archives déposées, décompactées
    S1/                             une simulation
        job.sh                      le script qui tourne (réécrit à chaque lancement)
        job.log                     la sortie de grompp et mdrun
        events.tsv                  ce que le job a signalé au serveur
        step6.0_minimization.*      les fichiers GROMACS de chaque étape (.tpr .log .edr .xtc .cpt .gro)
        .inputs                     la liste des entrées reçues : ce qu'un réplica recopie
    S2/                             un build
        input.pdb                   la protéine, nettoyée
        ligands/                    les petites molécules d'une scène, telles qu'antechamber les reçoit
        work/                       les fichiers intermédiaires
        system/                     les entrées produites : system.gro, topol.top, index.ndx, *.mdp, recipe.json
    S3/                             une analyse
        work/                       ses fichiers intermédiaires
        results/                    ses courbes (.xvg) et son film (film.xtc, film.gro)
    S4/                             un benchmark
        results/<réglage>/run1.log  le journal de chaque essai, avec la vitesse que GROMACS y annonce
```

Ces dossiers sont lisibles directement sur le stockage partagé : rien n'est enfermé dans une base.

## Quand une simulation échoue

Ouvrir l'onglet **Log** et chercher `Fatal error` : GROMACS y nomme le fichier et la cause.

| Message | Cause habituelle | Que faire |
|---|---|---|
| `Too many warnings` (grompp) | un avertissement non accepté | lire l'avertissement juste au-dessus ; s'il est attendu, recréer la simulation avec un `-maxwarn` plus grand |
| `number of coordinates … does not match topology` | la structure et la topologie ne décrivent pas le même système | vérifier la structure de départ choisie |
| `LINCS warnings`, `particles communicated to PME rank` | le système explose | revoir la minimisation et l'équilibration ; réduire le pas de temps |
| `Job lost … TIMEOUT` | le job a dépassé la limite de temps sans s'arrêter lui-même | « Continue » ; signaler si cela se répète |
| `Step … stopped before its end` | la limite de temps ne laisse pas le temps de démarrer l'étape | augmenter « Time limit » |
| `antechamber gave no parameters for …` (build) | la charge nette n'est pas celle de la molécule, ou il lui manque des hydrogènes | corriger la charge dans le panneau du ligand, ou refaire le fichier avec ses hydrogènes |

« Continue » reprend après correction : les étapes finies ne sont pas refaites.
