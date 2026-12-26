# Relancer le DTU avec Home Assistant

Cette procédure est facultative. Elle complète les capteurs en lecture seule de
[`boite_noire_hoymiles.yaml`](boite_noire_hoymiles.yaml). Elle commande un relais
externe et doit être configurée séparément dans Home Assistant. Elle ne modifie
pas les réglages Hoymiles et ne configure pas elle-même le blocage du cloud.

## Principe et prérequis

- Un relais compatible avec Home Assistant alimente **uniquement le DTU**. Son
  installation et son circuit doivent être adaptés et vérifiés par un
  professionnel compétent.
- Le capteur `Solaire état DTU` provient de l'intégration REST du projet. Les
  identifiants d'entité réels peuvent varier selon l'installation.
- Home Assistant doit pouvoir lire ce capteur et piloter le relais. Selon
  l'intégration du relais, la commande peut dépendre d'Internet et du cloud du
  fabricant, même si les mesures solaires sont locales.
- Vérifiez d'abord le fonctionnement normal du DTU et l'état de la régulation.
  Ne mettez pas deux systèmes de relance en concurrence sur le même relais.

Sur l'installation expérimentale, Home Assistant attend dix minutes d'état
`offline`, puis coupe le relais pendant 30 secondes avant de le rallumer. Une
limite d'une heure sépare deux relances déclenchées. La relance ne se déclenche
pas pour les états `waiting`, `unknown` ou `unavailable`, ni si le relais est
déjà éteint. Si le DTU reste continuellement hors ligne, un nouveau cycle
n'est pas déclenché par le même changement d'état.

La régulation n'est pas désactivée puis réactivée par ces automatisations. Dans
la version étudiée, elle attend le retour de mesures valides avant de reprendre.
Une désactivation manuelle de la régulation peut entraîner une demande de
limite à 100 % : vérifiez votre version et vos réglages avant toute modification.

## Suivi et remise sous tension

Créez dans Home Assistant une entrée logique nommée « DTU relance en cours »
qui conserve son dernier état après redémarrage. Vérifiez son identifiant et
adaptez-le dans les automatisations. L'automatisation de relance active cette
entrée avant de couper le relais et ne la désactive qu'après confirmation de
l'état allumé.

Une seconde automatisation vérifie l'entrée toutes les deux minutes. Si elle
est restée activée pendant au moins deux minutes, elle tente de rallumer le
relais et ne remet l'entrée à zéro qu'après confirmation de l'état allumé. Ce
mécanisme permet de retenter la remise sous tension après une interruption de
la séquence ou un redémarrage de Home Assistant. Il ne garantit pas la remise
sous tension si Home Assistant, le réseau, le relais ou son service cloud sont
indisponibles. Prévoyez un moyen de contrôle manuel.

L'exemple [`relance_dtu.example.yaml`](relance_dtu.example.yaml) correspond à
ces deux automatisations. Il faut remplacer l'identifiant du relais, contrôler
les autres identifiants, et créer l'entrée logique avant utilisation. Le modèle
de limitation horaire fait référence à l'identifiant de la première
automatisation : adaptez-le si Home Assistant lui attribue un autre nom.

## Ce qui a été vérifié

Le 26 décembre 2026, sur une installation, les actions ont été lancées
manuellement et surveillées : le relais s'est éteint puis rallumé, des mesures
DTU actualisées sont revenues, puis la régulation a repris après validation.
Le déclenchement automatique après dix minutes hors ligne n'a pas encore été
vérifié de bout en bout. L'exemple ne constitue pas une garantie pour un autre
matériel ou une autre configuration. Lors d'un essai surveillé, contrôlez
l'alimentation, la communication DTU et la reprise de la régulation.
