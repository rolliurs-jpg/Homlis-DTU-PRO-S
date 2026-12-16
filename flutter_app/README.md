# Mon solaire — application Flutter

Application Flutter Windows, Android, iOS et macOS. Elle lit les données du Raspberry et permet certaines commandes, notamment la régulation, les réglages et le redémarrage. L'adresse du Raspberry est saisie sur chaque appareil et enregistrée localement ; aucun appareil personnel n'est configuré par défaut. Un mode démonstration utilise des données fictives.

Les écrans comprennent le direct, les bilans, le budget, les relevés annuels, la batterie, les panneaux et l'état des équipements. Certaines fonctions du tableau web, notamment l'export et des réglages avancés, ne sont pas encore intégrées. L’application nécessite une installation Raspberry compatible ; la capacité de batterie affichée est actuellement fixée à 5,76 kWh.

Le Raspberry doit être accessible sur le Wi-Fi privé ou via Tailscale. Les adresses HTTP acceptées sont locales ou privées Tailscale. HTTP transporte les données sans chiffrement applicatif : utilisez le réseau privé ou Tailscale. HTTPS est aussi accepté.

## Développement

Installer Flutter stable et les outils Android et iOS, puis :

```sh
flutter pub get
flutter test
flutter run
```

Pour l'APK locale de test : `flutter build apk --debug`. Cette APK est signée avec une clé de débogage ; elle ne constitue pas une version destinée aux boutiques. Pour iOS, ouvrir `ios/Runner.xcworkspace` dans Xcode ou lancer `flutter run` avec un simulateur sélectionné. Une installation sur iPhone ou une distribution exige la signature Apple appropriée.

Pour macOS : `flutter build macos --release`. L'application est un client du Raspberry, pas le collecteur : elle ne le remplace pas et certaines commandes peuvent modifier ses réglages. Autoriser l'accès au réseau local si macOS le demande. Cette version n'inclut pas encore toutes les commandes du tableau web ; conserver l'application existante. Une distribution publique nécessitera une signature et une notarisation adaptées.

Ne pas inclure dans une publication les adresses personnelles, mots de passe, fichiers de configuration locaux, clés ou historiques réels.

## Windows x64 · 0.1.20+21

Avec Flutter 3.50.3 et Visual Studio (développement Desktop C++), lancez dans flutter_app les commandes flutter pub get, flutter test puis flutter build windows --release. Pour créer l’installateur avec Inno Setup 6, ouvrez Mon-solaire.iss et adaptez le chemin des bibliothèques Visual C++ x64 à votre installation.
