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

« Build a system », dans un projet, ouvre l'assistant.

| Builder | Ce qu'il construit | Il faut |
|---|---|---|
| **Protein in water** | une protéine soluble dans une boîte d'eau avec ions, tout-atome | le PDB de la protéine |
| **Martini 3 membrane** | une bicouche gros grain dans l'eau, avec ou sans protéine | la composition en lipides ; le PDB d'une protéine orientée selon z (OPM) si l'on en veut une |

L'assistant montre la molécule en 3D, ce qui sera gardé et écarté du fichier (l'eau, les ligands), puis une esquisse
et une **estimation** du système qui suivent chaque réglage. Le nombre réel de particules est donné par le build.

« Build » lance un job court, sans GPU. Sa page montre ses étapes ; une fois terminé, l'onglet 3D montre le système et
**« New simulation from this system »** ouvre la création d'une simulation sur les entrées qu'il a écrites, protocole
compris (minimisation, équilibrations, production).

Une **membrane tout-atome** ne se construit pas ici : la construire dans CHARMM-GUI (Membrane Builder) et importer
l'archive.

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
