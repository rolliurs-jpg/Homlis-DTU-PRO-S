import 'dart:io';
import 'dart:async';
import 'dart:convert';
import 'package:flutter_test/flutter_test.dart';
import 'package:mon_solaire_mobile/main.dart';

void main() {
  test('le bilan batterie récent est réutilisé mais actualisable manuellement', () {
    final now = DateTime(2026, 11, 30, 18);
    expect(shouldFetchBattery(hasData:true, updatedAt:now.subtract(const Duration(seconds:30)), now:now, silent:false, preferCache:true), isFalse);
    expect(shouldFetchBattery(hasData:true, updatedAt:now.subtract(const Duration(seconds:61)), now:now, silent:false, preferCache:true), isTrue);
    expect(shouldFetchBattery(hasData:true, updatedAt:now.subtract(const Duration(seconds:30)), now:now, silent:false, preferCache:false), isTrue);
    expect(shouldFetchBattery(hasData:false, updatedAt:null, now:now, silent:false, preferCache:true), isTrue);
  });
  test('le client lit les mesures JSON du serveur', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    server.listen((request) {
      expect(request.uri.path, '/api/status');
      request.response.headers.contentType = ContentType.json;
      request.response.write('{"current":{"production_w":123}}');
      request.response.close();
    });
    try {
      final result = await SolarClient(Uri.parse('http://127.0.0.1:${server.port}/')).get('api/status');
      expect(result['current']['production_w'], 123);
    } finally { await server.close(force: true); }
  });
  test('le délai du bilan batterie peut être plus long que celui du direct', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    server.listen((request) async {
      await Future<void>.delayed(const Duration(milliseconds:150));
      request.response.headers.contentType = ContentType.json;
      request.response.write('{"days":[{"date":"2026-11-27"}]}');
      await request.response.close();
    });
    try {
      final client=SolarClient(Uri.parse('http://127.0.0.1:${server.port}/'));
      final result=await client.get('api/battery-full',timeout:const Duration(seconds:2));
      expect((result['days'] as List).length,1);
    } finally { await server.close(force:true); }
  });
  test('commande utilise le jeton et ne cache pas les refus du Raspberry', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    server.listen((request) async {
      if (request.method == 'GET') { request.response.write("const ACTION_TOKEN='test_token-123';"); }
      else {
        expect(request.headers.value('X-Action-Token'), 'test_token-123');
        expect(request.contentLength, greaterThan(0));
        final data = jsonDecode(await utf8.decoder.bind(request).join());
        expect(data['action'], 'settings');
        request.response.headers.contentType = ContentType.json;
        request.response.write('{"error":"Mot de passe incorrect"}');
      }
      await request.response.close();
    });
    try { await expectLater(SolarClient(Uri.parse('http://127.0.0.1:${server.port}/')).action('settings', {}), throwsA(isA<Exception>())); }
    finally { await server.close(force:true); }
  });
  test('mesures et bilan sont demandés simultanément', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final bothStarted = Completer<void>();
    final requested = <String>{};
    server.listen((request) async {
      requested.add(request.uri.path);
      if (requested.contains('/api/status') && requested.contains('/api/report') && !bothStarted.isCompleted) bothStarted.complete();
      await bothStarted.future;
      request.response.headers.contentType = ContentType.json;
      request.response.write(request.uri.path == '/api/status' ? '{"current":{}}' : '{"production_kwh":2}');
      await request.response.close();
    });
    try {
      final client = SolarClient(Uri.parse('http://127.0.0.1:${server.port}/'));
      final pair = startDashboardRequests(client, endpoint:'api/report?period=today');
      final live = await pair.live.timeout(const Duration(seconds: 3));
      final report = await pair.details.timeout(const Duration(seconds: 3));
      expect(live.error, isNull);
      expect(report.data?['production_kwh'], 2);
      expect(requested, containsAll(['/api/status','/api/report']));
    } finally { if (!bothStarted.isCompleted) bothStarted.complete(); await server.close(force:true); }
  });
  test('une erreur de bilan ne masque pas les mesures en direct', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    server.listen((request) async {
      if (request.uri.path == '/api/status') { request.response.headers.contentType = ContentType.json; request.response.write('{"current":{"production_w":123}}'); }
      else { request.response.statusCode = 503; }
      await request.response.close();
    });
    try {
      final pair = startDashboardRequests(SolarClient(Uri.parse('http://127.0.0.1:${server.port}/')), endpoint:'api/battery-full');
      final live = await pair.live;
      final details = await pair.details;
      expect(live.data?['current']['production_w'], 123);
      expect(details.error, isNotNull);
    } finally { await server.close(force:true); }
  });
}
