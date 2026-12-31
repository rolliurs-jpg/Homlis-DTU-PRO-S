class SolarClient {
  SolarClient(this.base);
  final Uri base;
  Future<Map<String, dynamic>> get(String endpoint, {Duration timeout = const Duration(seconds: 25)}) async =>
      throw UnsupportedError('La démonstration web utilise des données fictives.');
  Future<Map<String, dynamic>> action(String name, Map<String, dynamic> values) async =>
      throw UnsupportedError('Les commandes sont désactivées en démonstration.');
}
