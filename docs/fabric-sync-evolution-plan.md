# Plan d'evolution de pvw fabric sync

## Objectif et decision

Conserver pvw-cli et faire evoluer sa synchronisation Fabric en reprenant les
capacites utiles observees dans PV2FAB, sans recopier son implementation ni
transformer le CLI en notebook.

Livrer d'abord les protections d'execution, puis le bilan de transition et,
seulement apres validation des API, les nouvelles operations de metadonnees.
Chaque lot est livrable independamment de la parite fonctionnelle complete.

Ce document est un plan, pas une annonce de fonctions deja disponibles.
Les commandes nouvelles ci-dessous sont des propositions d'interface.

### Etat d'implementation local - 7 decembre 2026

- Lots 0-1 : parcours `assess --plan-file` / `apply --plan-file` implemente et
  teste avec clients simules. Plan executable, checkpoint lie et rapport
  d'execution portent `schema_version: 1`. Le plan est cree sans remplacement ;
  operations, dependances, options, scope concret, tenant et empreintes des
  inputs sont figes. Les preconditions sont relues avant chaque ecriture.
- `--workspace-id` est obligatoire pour enregistrer un plan, sauf
  `--all-workspaces` explicite : ce dernier fige uniquement les workspaces
  actuellement visibles dans le catalogue, sans elargir le scope a la reprise.
  Les snapshots restent autonomes : appliquer le plan ne relit ni Purview,
  ni le snapshot, ni les decisions. Les empreintes ne sont pas des signatures ;
  faire approuver l'artefact par une revue/pipeline protege.
- Compatibilite : ancien assess/apply/run, prepare, mappings, snapshots et
  formes JSON/CSV existantes conserves. Les ecritures historiques avertissent
  du recalcul. `run` accepte maintenant `plan_file`, sans bascule implicite.
  Avec `--plan-file`, les options d'assessment sont refusees : les modifier
  exige un nouvel assessment et une nouvelle revue. Les rapports et
  checkpoints doivent utiliser des chemins distincts du plan et des inputs.
- Anciens checkpoints lisibles, champs inconnus conserves ; schemas inconnus
  refuses. Un ancien checkpoint ne peut pas reprendre un plan executable.
  Un checkpoint lie ne peut pas servir au recalcul historique. Pour le nouveau
  parcours : sortie 0 = succes/simulation, 1 = echec/artefact invalide,
  2 = conflit (ou erreur d'usage Click), 3 = resultat indetermine.
- Lot 2 partiel : une intention durable precede chaque mutation. Pour les
  plans revus, une relecture confirme les champs modifies, les associations
  et les identites creees avant `applied` ; trois tentatives de lecture sont
  prevues. Une intention non resolue bloque sa reexecution et ses dependances.
  Les anciens enregistrements sans preuve de relecture sont verifies a la
  reprise. `sync check --plan-file ... --checkpoint-file ...` fournit un
  diagnostic en lecture seule, sans attribuer ni resoudre les intentions.
  Une reprise inspecte toutes les intentions non resolues avant toute nouvelle
  ecriture : les valeurs ou associations correspondantes sont reconciliees
  sans rejouer, avec attribution `unproven` ; les creations exigent une
  identite de reponse enregistree et confirmee, jamais le seul nom. Toute
  intention restante bloque les nouvelles ecritures, meme independantes.
  La simulation ne modifie pas le checkpoint. Le transport ne repete pas les
  requetes non-lecture apres erreur de connexion et ne suit pas leurs
  redirections ; un 401 declenche toujours un renouvellement du jeton et
  une nouvelle tentative. Les lectures respectent `Retry-After`.
  La resolution des cas sans preuve suffisante et les operations longues restent
  a faire. Une limite de temps globale est disponible via
  `sync apply --timeout-seconds` et bloque toute nouvelle ecriture apres
  expiration ; une operation dont l'issue devient incertaine reste
  `indeterminate`. L'attribution non prouvee ne
  doit pas autoriser de rollback automatique.
- Lot 3 non livre : pas encore de rollback revu.
  Le rollback historique peut seulement previsualiser un checkpoint lie ;
  ses ecritures sont refusees, faute de preuves et de revue suffisantes.
- Pas de garantie atomique entre relecture et mutation : les clients actuels
  n'exposent pas de controle conditionnel pour ces operations. Fenetre de
  concurrence residuelle entre executants utilisant des checkpoints differents :
  utiliser un seul executant et un verrou externe de pipeline. Un verrou local
  exclusif protege chaque checkpoint ; un verrou abandonne exige confirmation
  de l'arret du run avant sa suppression manuelle.
  Aucune nouvelle preuve tenant, aucun commentaire Lakehouse ni sensibilite.
- Lot 4, partie rapport uniquement : `sync report --input-file ... --output-file ...`
  genere un HTML autonome depuis les assessments, rapports JSON ou plans executables
  existants. Synthese, dispositions, avant/apres, matching, inventaire non portable
  et actions manuelles sont presentes. La couverture complete, le preflight,
  la collecte classique et les preuves de verification dans le rapport restent non evaluees.
  Un exemple synthetique est fourni ; aucun moteur PV2FAB n'est embarque.

## 1. Point de depart verifie

Comparaison locale du 26 novembre 2026 avec PV2FAB 3.12.1.

| Capacite | Etat du CLI | Travail necessaire |
|---|---|---|
| Descriptions, noms, tags, domaines et affectations de workspaces | Existant | Conserver les conventions et ajouter les protections |
| Matching, mappings explicites et snapshots UC revus | Existant | Reutiliser ; ne pas creer un second parcours de decisions |
| Metadonnees non portables | Existant dans `NonPortableSummary` | Enrichir les dispositions et les actions, pas recreer l'inventaire |
| Empreintes et checkpoints | Existant pour les operations appliquees | Ajouter un plan revu persistant et versionne |
| Application du seul plan approuve | Absente du parcours actuel : `apply` recalcule le plan | Lot 1 |
| Verification des ecritures par relecture | Non presente dans les operations examinees | Lot 2 |
| Rollback avec controle des changements ulterieurs | Absent du parcours examine | Lot 3 |
| Bilan global de transition et preflight dedie | Couverture partielle | Lot 4 |
| Commentaires de tables et colonnes Lakehouse | Absents des types d'operations du sync | Lot 5 |
| Application de labels de sensibilite par mapping | Absente des types d'operations du sync | Lot 6, conditionnel |
| Collections classiques vers domaines/subdomaines | Non couverte par le seul parcours UC actuel | Evaluation et extension conditionnelle au lot 4 |
| Playbook d'exploitation et preuves de validation | Documentation existante a enrichir | Lot 7 |

Points d'ancrage dans le code :

- `purviewcli\cli\fabric.py:399-422` : `apply` reconstruit actuellement l'assessment.
- `purviewcli\sync\models.py:73-92` : operations et statuts disponibles.
- `purviewcli\sync\models.py:394-429` : inventaire non portable et plan existants.
- `purviewcli\sync\models.py:469-521` : etats avant/apres et checkpoints existants.
- `purviewcli\sync\execution.py:338-403` : execution des mutations existantes.
- `purviewcli\sync\execution.py:468-528` : rollback sans relecture prealable.
- `purviewcli\client\fabric_client.py:294-346` : transport HTTP a examiner pour
  les erreurs ambigues et les nouvelles operations asynchrones.

## 2. Regles communes a tous les lots

- Purview reste en lecture seule. Pas de deplacement de donnees ni de creation
  des objets metier Fabric cibles.
- Pas de copie, redistribution ou dependance embarquee de PV2FAB sans
  clarification des droits : son `lib\pyproject.toml:11` declare
  `LicenseRef-Proprietary`. Developpement independant sur contrats API publics.
- Conserver les tags namespaces existants, les decisions de matching et les
  options de preservation. Ne pas adopter silencieusement les troncatures,
  renommages ou autres conventions de PV2FAB.
- Ne pas presenter un nom transforme en tag comme un glossaire, un data product
  ou un CDE migre integralement.
- Nouvelles capacites d'ecriture en opt-in ; aucune nouvelle permission requise
  pour un usage qui ne les active pas.
- Pas de secrets dans les plans, checkpoints, exports ou rapports. Ne pas ajouter
  automatiquement les identites des proprietaires dans les descriptions.
- Definir un seul outil responsable d'un champ sur un objet donne. Ne pas faire
  gerer les memes champs concurremment par PV2FAB et pvw-cli.
- Une API annoncee ou un test simule ne prouve pas une capacite validee en tenant.

## Lot 0 - Fixer les contrats et la compatibilite

Priorite : P0. Prerequis : aucun.

Travail :

1. Figer les schemas actuels avec des fixtures de plans, rapports, decisions et
   checkpoints representatifs.
2. Definir les schemas versionnes du plan executable, du journal et des rapports.
   Separer le plan approuve immuable des resultats d'execution mutables.
3. Definir les codes de sortie : succes, conflit, echec, resultat indetermine.
   Un resultat indetermine ne doit jamais compter comme un succes.
4. Documenter la transition de l'ancienne interface et des anciens checkpoints.
   Les commandes `prepare`, les snapshots et les mappings restent utilisables.
5. Reutiliser les modes d'authentification existants ; ne pas ajouter un nouveau
   mecanisme uniquement pour ressembler au notebook PV2FAB.

Validation :

- Fixtures couvrant le live, le snapshot et les anciens checkpoints.
- Relecture d'un ancien fichier sans perte silencieuse d'information.
- Schema inconnu ou preuve insuffisante : diagnostic explicite, pas de mutation.

## Lot 1 - Appliquer exactement le plan revu

Priorite : P0. Prerequis : lot 0.

Interface proposee :

```powershell
pvw fabric sync assess --workspace-id <id> --plan-file .\plan.json
pvw fabric sync apply --plan-file .\plan.json --checkpoint-file .\run.json
pvw fabric sync apply --plan-file .\plan.json --checkpoint-file .\run.json --apply
```

Le deuxieme appel reste une simulation. L'execution reelle ne reconstruit plus
les operations a partir d'une nouvelle extraction Purview.

Travail :

- Enregistrer les operations, dependances, sources, cibles, valeurs avant,
  valeurs souhaitees, options et identite du tenant.
- Calculer une empreinte canonique excluant les champs volatils. Lier le
  checkpoint au plan, au tenant et aux empreintes des entrees.
- Refuser fichiers invalides, options incompatibles, tenant different et
  checkpoint associe a un autre plan.
- Exiger un perimetre explicite de workspaces ; un mode tous-workspaces doit
  etre explicitement demande et inscrit dans le plan.
- Relire les preconditions Fabric avant mutation. Une divergence bloque
  l'operation ; elle ne declenche pas un nouveau plan automatique.
- Utiliser un controle de concurrence conditionnel si l'API le permet.
  Sinon, documenter la fenetre de concurrence residuelle.
- Traiter l'empreinte comme un controle de coherence, pas comme une signature
  d'approbation : une personne peut modifier un fichier et recalculer son hash.
  L'approbation organisationnelle passe par la revue de l'artefact, par exemple
  dans un pipeline avec environnement protege.

Compatibilite :

- Introduire le parcours par fichier sans supprimer immediatement le parcours
  historique.
- Avertir lors des ecritures historiques qui recalculent le plan ; faire leur
  bascule obligatoire dans une version annoncee, avec guide de migration.
- Ne pas changer silencieusement le comportement des taches planifiees `run`.

Fichiers : `cli\fabric.py`, `sync\models.py`, `sync\state.py`,
`sync\service.py`, `sync\execution.py` ; nouveau module dedie au plan si utile.

Tests : plan altere, changement de tenant, scope vide, cible modifiee, options
divergentes, ancien checkpoint et reprise du meme plan sans doublon.

Critere de sortie : aucune operation non presente dans l'artefact revu ne peut
etre executee dans le nouveau parcours.

## Lot 2 - Verifier les mutations et reconcilier les erreurs ambigues

Priorite : P0. Prerequis : lot 1.

Travail :

- Persister l'intention et l'etat avant avant chaque requete mutante.
- Relire les champs modifies apres ecriture ; stocker l'etat observe plutot
  que recopier le payload comme preuve de succes.
- Pour tags et domaines, verifier les ensembles ou associations concernes
  sans exiger que tout l'objet soit identique.
- Borner l'attente de coherence eventuelle ; respecter `Retry-After` et
  prendre en charge les operations longues lorsque le contrat API le requiert.
- Auditer les retries du transport : ne jamais rejouer aveuglement une creation
  apres timeout ou deconnexion. Reconcilier d'abord l'etat de la cible.
- Ajouter des etats distinguant confirme, en attente, en conflit et indetermine.
- Bloquer les dependances d'une operation echouee ou indeterminee.
- A la reprise, verifier les operations incertaines avant toute nouvelle ecriture.
- Diagnostic en lecture seule : `pvw fabric sync check --plan-file .\plan.json
  --checkpoint-file .\run.json` ; le plan reste necessaire pour les valeurs
  cibles, absentes du seul checkpoint.

Fichiers : `sync\execution.py`, `sync\models.py`, `sync\state.py`,
`sync\service.py`, `sync\reporting.py`, `client\fabric_client.py`, `cli\fabric.py`.

Tests : HTTP reussi sans modification effective, retard de lecture, timeout
apres modification effective, creation ambigue, reprise apres interruption,
limitation de debit et dependance non satisfaite.

Critere de sortie : un succes signifie une valeur cible relue et confirmee ;
une erreur reseau ne provoque ni doublon ni succes suppose.

## Lot 3 - Rendre le rollback conservateur et revu

Priorite : P0. Prerequis : lot 2.

Travail :

- Construire un artefact de rollback depuis les seules operations confirmees,
  puis imposer sa revue avant execution.
- Comparer chaque champ courant a l'etat apres ecriture confirme. Ne restaurer
  la valeur avant que si le champ n'a pas diverge.
- Recontroler au moment d'executer : le dry-run precedent ne suffit pas.
- Pour les tags, ne retirer que les associations creees par le run et dont
  l'attribution reste suffisamment certaine ; conserver les tags preexistants.
- Ne supprimer aucune definition de tag ou domaine creee.
- Ne pas reaffecter automatiquement un workspace deja deplace par un tiers ;
  classer les situations non prouvables en action manuelle.
- Persister les resultats de rollback et verifier leur effet par relecture.
- Ancien checkpoint sans preuve suffisante : lecture et diagnostic possibles,
  mais pas de restauration automatique supposee sure.

Limite a rendre visible : une suppression puis une recreation externe de la meme
association de tag peut etre indetectable. Une egalite de valeur ne prouve pas
l'absence de changement intermediaire ; ne pas promettre un undo parfait.

Tests : champ inchange, champ modifie par un tiers, tags preexistants, domaine
reaffecte, dry-run devenu obsolete, ancien checkpoint et second rollback.

Critere de sortie : aucun champ divergent n'est ecrase ; les cas incertains
apparaissent dans le rapport avec une action explicite.

## Lot 4 - Enrichir le preflight et le bilan de transition

Priorite : P1. Prerequis : lot 0 pour le modele de rapport ; lots 1-3 avant
de declarer le parcours complet exploitable.

Travail :

- Etendre `capabilities.py` et `NonPortableSummary` avec deux axes distincts :
  support technique et disposition de transition.
- Dispositions : projection Fabric, transition native Purview, conserve dans
  Purview, action manuelle. Ajouter un etat inconnu/non evalue.
- Presenter les pertes semantiques : un nom peut devenir un tag alors que
  definitions, hierarchie, relations et responsabilites restent dans Purview.
- Ajouter pour chaque resultat la source, la couverture de collecte, la raison,
  l'action attendue et les preuves de validation.
- Ne jamais afficher zero lorsqu'une source n'a pas ete lue ou qu'un droit manque.
- Inventorier progressivement le classique et UC avec les clients existants :
  glossaires, collections, domaines, owners/stewards, relations, workflows,
  politiques et qualite seulement lorsque les contrats de lecture sont verifies.
- Pour les collections classiques, etudier un mapping explicite vers domaines
  et un niveau de sous-domaines. Profondeurs excedentaires, collisions et
  affectations concurrentes restent en revue manuelle.
- Ne pas automatiser la transition classique vers UC : fournir les constats et
  le chemin natif Microsoft, apres verification de sa documentation actuelle.
- Ajouter un preflight en lecture seule : identites/tenant, acces aux sources,
  acces aux workspaces, API necessaires au plan et restrictions connues.
  Distinguer une verification impossible d'une permission effectivement validee.
- Permettre l'assessment sans droits admin ; marquer les capacites non accessibles
  plutot que leur inventer un resultat.
- Produire JSON et CSV enrichis en preservant les champs existants.

Fichiers : `sync\capabilities.py`, `sync\models.py`, `sync\service.py`,
`sync\purview_to_fabric.py`, `sync\reporting.py`, `cli\fabric.py` et clients de
lecture existants selon les sources retenues.

Tests : metadata projetee et semantique conservee simultanement, source absente,
403, source partiellement lisible, mapping ambigu, hierarchie trop profonde,
profil sans admin et coexistence avec les tags namespaces actuels.

Critere de sortie : le rapport distingue ce qui est connu, non portable,
inaccessible et manuel sans pretendre migrer tout Purview.

## Lot 5 - Ajouter les commentaires Lakehouse en opt-in

Priorite : P2. Prerequis : lots 1-3 ; preuve API en tenant avant implementation
du chemin d'ecriture.

Travail :

- Verifier les API publiques actuelles de lecture/ecriture des commentaires,
  les audiences de tokens, permissions, operations longues et limites.
- Inventorier schema, table et colonne ; imposer des identifiants/mappings
  non ambigus. Ne pas apparier automatiquement sur un nom seul.
- Ajouter deux types d'operations : commentaire de table et de colonne.
- Preserver les commentaires existants par defaut et rendre tout remplacement
  explicite dans le plan revu.
- Exclure les shortcuts et les cibles Warehouse, SQL et mirrored du premier lot.
- Si le snapshot ne contient pas la source necessaire, demander une collecte
  explicite plutot qu'un appel live Purview cache.
- Integrer verification, coherence eventuelle, reprise et rollback conservateur.

Tests : schema homonyme, colonne absente, shortcut, cible non supportee,
commentaire existant, caracteres speciaux et retard de visibilite.

Critere de sortie : un pilote non productif prouve le cycle
assess -> plan revu -> apply -> check -> rollback sur une table et ses colonnes.
Sans API validee : rester en inventaire, sans repli vers une ecriture improvisee.

## Lot 6 - Ajouter les labels de sensibilite, sous conditions

Priorite : P2, conditionnel. Prerequis : lots 1-3 et tenant de test avec licences
et permissions appropriees. Independent du lot 5.

Distinction : les labels libres Atlas deja projetes comme tags ne sont pas les
labels de sensibilite Microsoft Information Protection.

Travail :

- Verifier le contrat public actuel des API Fabric et les restrictions par type
  d'objet, identite, licence et politique.
- Accepter un mapping explicite et revu vers des GUID de labels autorises.
  Ne pas inventer une detection automatique du label Purview par asset.
- Identifier la provenance et la cible du mapping ; rejeter toute ambiguite.
- Aucun retrait ou remplacement d'un label existant par defaut. Tout conflit
  exige une nouvelle decision ; le premier lot ne prend pas en charge les
  retrogradations ni suppressions.
- Integrer preflight, plan fige, relecture et journal.
- Indiquer clairement que le rollback generique ne retire pas ces labels.
- Ne pas creer ni modifier les definitions, politiques ou droits des labels.

Tests : GUID invalide, mapping ambigu, cible non eligible, label existant
different, droit absent, resultat partiel d'une operation bulk et verification.

Critere de sortie : validation live documentee sur un tenant equipe.
Le support propose par PV2FAB n'est pas cette preuve : son `docs\SCOPE.md:94`
declare que ses labels ne sont pas testes dans son tenant.

## Lot 7 - Livrer le parcours operateur et les preuves

Priorite : P1, incremental. Prerequis : chaque lot documente ses changements ;
validation finale apres les lots retenus pour la livraison.

- Mettre a jour `docs\fabric-sync-guide.md`,
  `docs\fabric-sync-feature-parity.md` et
  `docs\purview-to-fabric-onelake-sync.md`.
- Fournir un playbook CLI : preparation, perimetre, preflight, assessment,
  arbitrage, approbation du plan, apply, check, rollback et restitution.
- Documenter les droits minimaux par fonction et le mode sans droits admin.
- Fournir des exemples anonymises de plans, rapports et conflits.
- Publier une matrice distinguant tests simules, contrat documente et preuve
  tenant, avec limites connues et absence eventuelle de validation a l'echelle.
- Tester la compatibilite des scripts existants, des sorties JSON et des
  checkpoints, et documenter les deprecations avant leur activation.

Critere de sortie : un operateur suit le parcours sur un tenant non productif
sans devoir consulter le code ou le notebook PV2FAB.

## 3. Validation et decoupage des livraisons

Tests cibles a enrichir selon le lot :

- `tests\test_fabric_cli.py`
- `tests\test_fabric_client.py`
- `tests\test_purview_to_fabric_planning.py`
- `tests\test_sync_execution.py`
- `tests\test_sync_service.py`
- `tests\test_sync_state.py`
- `tests\test_fabric_capabilities.py`
- `tests\test_uc_export.py` uniquement si les schemas d'export sont touches.

Commande cible initiale, a reduire aux fichiers modifies pour chaque lot :

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_fabric_cli.py tests\test_fabric_client.py tests\test_purview_to_fabric_planning.py tests\test_sync_execution.py tests\test_sync_service.py tests\test_sync_state.py tests\test_fabric_capabilities.py
```

Executer les controles existants Black, isort et Flake8 sur les fichiers touches,
puis les tests d'integration pertinents si les parcours partages changent.
Une campagne live exige un perimetre non productif approuve et ne s'execute pas
automatiquement dans les tests unitaires.

Livraisons recommandees :

| Livraison | Lots | Resultat |
|---|---|---|
| A - Socle fiable | 0, 1, 2, 3 et documentation associee | Plan revu, verification et rollback conservateur |
| B - Bilan de transition | 4 et documentation associee | Diagnostic exploitable et perimetre classique explicite |
| C - Metadonnees Lakehouse | 5 | Commentaires verifies, opt-in |
| D - Sensibilite | 6 | Mapping explicite, seulement apres preuve tenant |

Ordre de demarrage : lot 0 puis lot 1. Ne pas attendre les lots 5 et 6 pour
livrer les protections utiles aux utilisateurs actuels.

## 4. Hors perimetre

- Copier des donnees ou creer les objets metier Fabric.
- Remplacer Purview, migrer integralement le lineage ou traduire automatiquement
  ses politiques d'acces en permissions Fabric.
- Convertir les tags en glossaire structure sans API et modele equivalents.
- Construire un notebook, une interface graphique ou un clone complet de PV2FAB.
- Ajouter une copie automatique des owners dans les descriptions.
- Promettre une validation production ou grande echelle sans campagne dediee.

## 5. Sources et limites de ce plan

Sources locales PV2FAB :

- `C:\Dvlp\Projects\Purview\Purview-to-Fabric\docs\SCOPE.md:22-35` :
  dispositions et couverture.
- `C:\Dvlp\Projects\Purview\Purview-to-Fabric\docs\SCOPE.md:68-102` :
  limites, rollback et preuves de tests.
- `C:\Dvlp\Projects\Purview\Purview-to-Fabric\lib\pyproject.toml:11-16` :
  licence declaree et distribution privee.
- `C:\Dvlp\Projects\Purview\Purview-to-Fabric\playbook\README.md` :
  parcours operateur.

La comparaison est statique sur les checkouts locaux ; aucune execution contre
Purview ou Fabric n'a ete faite pour etablir ce plan. Les API, limites et droits
des nouveaux connecteurs devront etre reverifies avant leur implementation.
