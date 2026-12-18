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

« Remove » retire un projet ou une simulation de nanoflipper **sans rien supprimer du disque**.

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
6. « Create and queue ».

Chaque étape part de la structure écrite par la précédente. Le dossier d'entrées est **copié** dans la simulation :
l'original n'est pas modifié.

## Suivre une simulation

La page d'une simulation montre :

- **l'avancement** : part du total, étape en cours, vitesse en ns/jour, temps restant estimé ;
- **Steps** : chaque étape, son état, sa durée et sa vitesse ;
- **Curves** : température, pression, énergie potentielle, densité, dimensions de la boîte ; « More » ajoute n'importe
  quel autre terme du fichier d'énergie. Survoler une courbe donne la valeur ; « Table » donne les nombres et un export
  CSV. Les longues séries sont affichées en moyennes par blocs ;
- **Log** : la sortie de grompp et de mdrun ;
- **Files** : les fichiers du dossier, à ouvrir ou télécharger un par un, ou tous ensemble en un zip (sans les
  trajectoires par défaut) ;
- **3D view** : la dernière structure. Pendant une étape, c'est le dernier point de reprise écrit par mdrun (toutes
  les 5 minutes). L'eau est masquée par défaut ; « Side » et « Top » orientent la vue.

## Arrêter, reprendre, prolonger

- **Stop** arrête proprement : GROMACS écrit un point de reprise.
- **Continue** relance une simulation arrêtée ou en échec : les étapes finies sont sautées, l'étape interrompue
  reprend à son point de reprise.
- **Les longues simulations se découpent seules.** Chaque job s'arrête de lui-même un peu avant la limite de temps
  de sa lane, et le suivant prend le relais. Le compteur « Launches » monte : c'est normal.
- **Extend** fait durer plus longtemps la dernière étape d'une simulation terminée ; elle repart de son dernier point
  de reprise et ses fichiers s'allongent.

Un job annulé à la main sur la machine (`scancel`) n'est pas relancé tout seul.

## Construire un système

« Build a system », dans un projet, propose trois builders.

| Builder | Ce qu'il construit | Il faut |
|---|---|---|
| **All-atom scene** (l'éditeur 3D) | des protéines placées librement, avec ou sans bicouche, dans l'eau avec ions, tout-atome (AMBER, Lipid21) | des PDB, ou des codes PDB ou OPM |
| **Protein in water** | une protéine soluble dans une boîte d'eau avec ions, tout-atome | le PDB de la protéine |
| **Martini 3 membrane** | une bicouche gros grain dans l'eau, avec ou sans protéine | la composition en lipides ; le PDB d'une protéine orientée selon z (OPM) si l'on en veut une |

### L'éditeur de scène tout-atome

On compose le système comme on le voit : ce qui est dessiné est ce qui sera construit, atome pour atome.

1. **Ajouter des molécules** : « Add PDB files » (ou déposer des fichiers sur la scène), ou un code à quatre
   caractères — **OPM** pour une protéine membranaire déjà orientée, **PDB** sinon. Ne sont gardées que les protéines :
   eau, ligands, ions et sucres du fichier sont écartés, et listés sous la molécule. Les hydrogènes sont reconstruits,
   les ponts disulfure trouvés ; là où des résidus manquent, la chaîne est coupée (c'est dit aussi).
2. **Placer** : cliquer une molécule, puis tirer une flèche pour la **déplacer**, ou passer sur « Turn » et tirer un
   anneau pour la **tourner**. Les nombres (position en nm, rotation en degrés) se règlent aussi à la main. Au
   clavier, dans la scène : flèches et Page ↑/↓ pour déplacer, G et R pour changer d'outil, D pour dupliquer, Suppr
   pour enlever, F pour recadrer.
3. **La membrane** est le plan z = 0. Une protéine venue d'OPM s'y trouve déjà. Pour une autre, **« Insert in the
   bilayer »** cherche sa ceinture hydrophobe et la met en place (à quelques degrés près : vérifier, ajuster ; la
   couleur « hydrophobic and charged » aide). Une protéine soluble est posée dans l'eau, au-dessus. Chaque feuillet a
   sa composition : lipides et proportions, cholestérol compris.
4. **La boîte suit les molécules** : carrée dans le plan de la membrane, cubique dans l'eau seule, avec la marge et
   l'épaisseur d'eau demandées. On peut aussi fixer sa taille en x et y. Une bicouche seule se construit en donnant
   sa taille.
5. **Ions, modèle, protocole** : sel et cation ; ff14SB ou ff19SB, eau TIP3P ou OPC ; température, durées.
6. **« Build »**. L'estimation (lipides, eau, atomes) est donnée avant ; le build donne les nombres réels.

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

Limites : protéines seulement (pas de ligand ni de sucre), champs de force AMBER, histidines selon leur nom (HIS
devient HIE). Pour CHARMM36 ou un ligand, construire dans CHARMM-GUI et importer l'archive.

### Les deux assistants

L'assistant montre la molécule en 3D, ce qui sera gardé et écarté du fichier (l'eau, les ligands), puis une esquisse
et une **estimation** du système qui suivent chaque réglage. Le nombre réel de particules est donné par le build.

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
jeton d'API CryoPlug. L'agent agit avec les droits de la personne qui a créé le jeton. Il peut regarder, créer, lancer,
arrêter et prolonger ; il ne peut rien supprimer ni exécuter de commande.

## Où sont les fichiers

```
<projects_root>/P1/                 le projet
    imports/<archive>/              les archives déposées, décompactées
    S1/                             une simulation
        job.sh                      le script qui tourne (réécrit à chaque lancement)
        job.log                     la sortie de grompp et mdrun
        events.tsv                  ce que le job a signalé au serveur
        step6.0_minimization.*      les fichiers GROMACS de chaque étape (.tpr .log .edr .xtc .cpt .gro)
    S2/                             un build
        input.pdb                   la protéine, nettoyée
        work/                       les fichiers intermédiaires
        system/                     les entrées produites : system.gro, topol.top, index.ndx, *.mdp, recipe.json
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

« Continue » reprend après correction : les étapes finies ne sont pas refaites.
