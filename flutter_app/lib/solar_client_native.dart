import 'dart:convert';
import 'dart:io';

class SolarClient {
  SolarClient(this.base);
  final Uri base;
  Future<Map<String, dynamic>> action(String name, Map<String, dynamic> values) async {
    final client = HttpClient()..connectionTimeout = const Duration(seconds: 10);
    try {
      final page = await client.getUrl(base.resolve('/'));
      page.followRedirects = false;
      final response = await page.close().timeout(const Duration(seconds: 15));
      if (response.statusCode != 200) throw const HttpException('Impossible de préparer la commande');
      final html = await response.transform(utf8.decoder).join();
      final match = RegExp(r"ACTION_TOKEN='([A-Za-z0-9_-]+)'").firstMatch(html);
      if (match == null) throw const FormatException('Jeton de commande indisponible');
      final request = await client.postUrl(base.resolve('/api/action'));
      request.followRedirects = false;
      request.headers.contentType = ContentType.json;
      request.headers.set('X-Action-Token', match.group(1)!);
      final payload = utf8.encode(jsonEncode({'action': name, 'values': values}));
      request.contentLength = payload.length;
      request.add(payload);
      final result = await request.close().timeout(const Duration(seconds: 25));
      final body = await result.transform(utf8.decoder).join();
      if (result.statusCode != 200) throw HttpException('Commande refusée (${result.statusCode})');
      final data = jsonDecode(body);
      if (data is! Map<String, dynamic>) throw const FormatException('Réponse invalide');
      if (data['error'] != null) throw Exception(data['error']);
      return data;
    } finally { client.close(force: true); }
  }
  Future<Map<String, dynamic>> get(String endpoint, {Duration timeout = const Duration(seconds: 25)}) async {
    final client = HttpClient()..connectionTimeout = const Duration(seconds: 10);
    try {
      final request = await client.getUrl(base.resolve(endpoint));
      request.followRedirects = false;
      request.headers.set(HttpHeaders.acceptHeader, 'application/json');
      final response = await request.close().timeout(timeout);
      if (response.statusCode != 200) throw HttpException('Réponse ${response.statusCode}');
      final decoded = jsonDecode(await response.transform(utf8.decoder).join().timeout(timeout));
      if (decoded is! Map<String, dynamic>) throw const FormatException('Données invalides');
      return decoded;
    } finally { client.close(force: true); }
  }
}

