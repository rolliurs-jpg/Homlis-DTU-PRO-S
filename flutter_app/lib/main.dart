import 'dart:async';
import 'dart:convert';
import 'dart:io';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart' show ValueListenable, defaultTargetPlatform;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:intl/date_symbol_data_local.dart';
import 'package:intl/intl.dart';
import 'equipment.dart';
import 'energy_chart.dart';
import 'battery_cycle.dart';
import 'solar_panels.dart';
import 'annual_summary.dart';

const bg = Color(0xff071321);
const panel = Color(0xff101f31);
const raised = Color(0xff172b42);
const line = Color(0xff2a3c51);
const lavender = Color(0xffb79aff);
const green = Color(0xff4ee2a4);
const gold = Color(0xffffd27a);
const blue = Color(0xff94baff);
const dischargeRed = Color(0xffff8797);
typedef Json = Map<String, dynamic>;

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await initializeDateFormatting();
  runApp(const SolarApp());
}

Uri? validateAddress(String input) {
  final uri = Uri.tryParse(input.trim());
  if (uri == null || !['http', 'https'].contains(uri.scheme) || uri.host.isEmpty ||
      uri.userInfo.isNotEmpty || uri.hasQuery || uri.hasFragment ||
      (uri.path.isNotEmpty && uri.path != '/')) { return null; }
  if (uri.scheme == 'http') {
    final host = uri.host.toLowerCase(), ip = InternetAddress.tryParse(host);
    final octets = ip?.type == InternetAddressType.IPv4 ? ip!.rawAddress : null;
    final privateIp = octets != null && (octets[0] == 10 || octets[0] == 127 ||
        (octets[0] == 192 && octets[1] == 168) || (octets[0] == 172 && octets[1] >= 16 && octets[1] <= 31) ||
        (octets[0] == 100 && octets[1] >= 64 && octets[1] <= 127));
    if (!privateIp && host != 'localhost' && !host.endsWith('.local') && !host.endsWith('.ts.net')) return null;
  }
  return uri.replace(path: '/');
}

String number(dynamic value, String unit, {int decimals = 0}) {
  if (value is! num || !value.isFinite) return '—';
  return '${value.toStringAsFixed(decimals).replaceAll('.', ',')} $unit';
}

Color? batteryFlowColor(Map current, String key, DateTime now, {bool connected = true}) {
  final power = current[key], stamp = current['battery_timestamp'];
  if (!connected || power is! num || !power.isFinite || power <= 0 || stamp is! num || (now.millisecondsSinceEpoch / 1000 - stamp).abs() > 90) return null;
  return key == 'battery_ac_discharge_w' ? dischargeRed : green;
}

String surplusReason(Map control, Map current, DateTime now, {required bool connected}) {
  final reason = control['reason'];
  if (reason is! String) return '';
  if (!reason.startsWith('Mesures absentes ou anciennes')) return reason;
  final timestamp = DateTime.tryParse('${current['timestamp'] ?? ''}');
  final production = current['production_w'];
  final proxy = current['hoymiles_proxy'];
  final fresh = connected && timestamp != null && now.difference(timestamp).inSeconds.abs() <= 90;
  if (fresh && production is num && production.isFinite && production >= 0 && production < 10 && proxy is Map && proxy['state'] == 'offline') {
    return 'En attente de reprise de la production solaire. Les réglages actuels sont conservés.';
  }
  return 'Régulation en attente : vérification des données en cours. Les réglages actuels sont conservés.';
}

String deviceDateLocale() => WidgetsBinding.instance.platformDispatcher.locale.toString();
String? monthYear(dynamic value, {String? locale}) {
  final date = DateTime.tryParse('${value ?? ''}');
  return date == null ? null : DateFormat.yMMMM(locale ?? deviceDateLocale()).format(date);
}
String? shortDate(dynamic value, {String? locale}) {
  final date = DateTime.tryParse('${value ?? ''}');
  if (date == null) return null;
  return DateFormat.yMd(locale ?? deviceDateLocale()).format(date);
}
String? dateAndTime(dynamic value, {String? locale}) {
  final date = DateTime.tryParse('${value ?? ''}');
  if(date == null) return null;
  return DateFormat.yMd(locale ?? deviceDateLocale()).add_jm().format(date.toLocal());
}

class SolarApp extends StatelessWidget {
  const SolarApp({super.key});
  @override
  Widget build(BuildContext context) => MaterialApp(
    title: 'Mon solaire', debugShowCheckedModeBanner: false,
    theme: ThemeData.dark(useMaterial3: true).copyWith(
      scaffoldBackgroundColor: bg,
      colorScheme: ColorScheme.fromSeed(seedColor: green, brightness: Brightness.dark).copyWith(surface: panel, primary: green),
      appBarTheme: const AppBarTheme(backgroundColor: bg, foregroundColor: Color(0xffedf4ff), elevation: 0, titleTextStyle: TextStyle(color: Color(0xffedf4ff), fontSize: 20, fontWeight: FontWeight.w700)),
      cardTheme: CardThemeData(color: panel, margin: const EdgeInsets.symmetric(vertical: 6), elevation: 0, shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20), side: const BorderSide(color: line))),

    ), home: const Dashboard(),
  );
}

class SolarClient {
  SolarClient(this.base);
  final Uri base;
  Future<Json> action(String name, Map<String, dynamic> values) async {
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
  Future<Json> get(String endpoint, {Duration timeout = const Duration(seconds: 25)}) async {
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

bool shouldFetchBattery({required bool hasData, required DateTime? updatedAt, required DateTime now, required bool silent, required bool preferCache}) {
  final age = updatedAt == null ? null : now.difference(updatedAt).inSeconds;
  final fresh = hasData && age != null && age >= 0 && age < 60;
  return !(fresh && (silent || preferCache));
}

typedef FetchOutcome = ({Json? data, Object? error});
Future<FetchOutcome> _settle(Future<Json> future) async {
  try { return (data: await future, error: null); }
  catch (error) { return (data: null, error: error); }
}

/// Starts both requests immediately and captures failures independently.
({Future<FetchOutcome> live, Future<FetchOutcome> details}) startDashboardRequests(
  SolarClient client, {String? endpoint, Duration timeout = const Duration(seconds: 25), Json? cached}) {
  final live = _settle(client.get('api/status'));
  final details = endpoint == null
      ? Future<FetchOutcome>.value((data: cached, error: null))
      : _settle(client.get(endpoint, timeout: timeout));
  return (live: live, details: details);
}

class Dashboard extends StatefulWidget {
  const Dashboard({super.key});
  @override State<Dashboard> createState() => _DashboardState();
}

class _DashboardState extends State<Dashboard> {
  static const pages = ['Direct', 'Bilan journalier', 'Budget mensuel', 'Annuel', 'Batterie', 'Panneaux', 'Équipements'];
  static const icons = [Icons.home_outlined, Icons.today, Icons.euro, Icons.calendar_month, Icons.battery_charging_full, Icons.solar_power, Icons.settings];
  Uri? address;
  bool demo = false, loading = false, requesting = false, statusReachable = false, pollingLive = false;
  String? error;
  int selected = 0, generation = 0;
  int lastBilan = 1;
  String period = 'today', chartPeriod = 'today';
  DateTime budgetMonth = DateTime(DateTime.now().year, DateTime.now().month);
  String get budgetPeriod { final now = DateTime.now(); return budgetMonth.year == now.year && budgetMonth.month == now.month ? 'month' : 'month:${budgetMonth.year.toString().padLeft(4, '0')}-${budgetMonth.month.toString().padLeft(2, '0')}'; }
  void changeBudgetMonth(int offset) { final next = DateTime(budgetMonth.year, budgetMonth.month + offset); final now = DateTime.now(); if (next.year < 2000 || next.isAfter(DateTime(now.year, now.month))) return; setState(() { budgetMonth = next; report = reportCache[budgetPeriod]; }); refresh(preferCache: true); }
  String? selectedCycleDay;
  String? chartError;
  bool chartLoading = false;
  List? chartHistory;
  Json? status, report, battery, settings;
  Json? annualReportState;
  final Map<String, Json> reportCache = {};
  final ValueNotifier<double?> liveTemperature = ValueNotifier<double?>(null);
  void updateTemperature(Json? data) { final value = data?['raspberry_temperature_c']; liveTemperature.value = value is num && value.isFinite ? value.toDouble() : null; }
  DateTime? settingsUpdated, batteryUpdated;
  Timer? timer;

  @override void initState() { super.initState(); init(); }
  Future<void> init() async {
    final prefs = await SharedPreferences.getInstance();
    final saved = prefs.getString('dashboard_url');
    if (!mounted) return;
    if (saved != null && validateAddress(saved) != null) {
      setState(() => address = validateAddress(saved));
      refresh();
    }
    timer = Timer.periodic(const Duration(seconds: 5), (tick) { if (!mounted || (address == null && !demo)) return; if (selected == 0 || tick.tick % 3 == 0) { if (requesting && selected == 4 && !demo) { refreshLiveDuringBattery(); } else { refresh(silent: true); } } });
  }
  @override void dispose() { timer?.cancel(); liveTemperature.dispose(); super.dispose(); }

  Future<void> changeAddress() async {
    final result = await showDialog<String>(context: context, builder: (_) => AddressDialog(initialAddress: address?.toString() ?? ''));
    if (!mounted || result == null) return;
    final uri = validateAddress(result);
    if (uri == null) { ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Adresse invalide. Utilisez une adresse locale ou Tailscale, ou une adresse HTTPS.'))); return; }
    final prefs = await SharedPreferences.getInstance(); await prefs.setString('dashboard_url', uri.toString());
    if (!mounted) return;
    updateTemperature(null);
    setState(() { address = uri; demo = false; status = null; statusReachable = false; report = null; annualReportState = null; reportCache.clear(); battery = null; batteryUpdated = null; settings = null; settingsUpdated = null; chartPeriod = 'today'; chartHistory = null; chartError = null; });
    refresh();
  }

  Future<void> refresh({bool silent = false, bool preferCache = false}) async {
    if (silent && (loading || requesting)) return;
    if (demo) { ++generation; requesting = false; final demoData = demoStatus(); updateTemperature(demoData); setState(() { status = demoData; statusReachable = true; report = demoReport(); annualReportState = null; battery = demoBattery(); settings = demoSettings(); settingsUpdated = DateTime.now(); error = null; loading = false; }); return; }
    if (address == null) return;
    final ticket = ++generation, page = selected, selectedPeriod = period, selectedBudgetPeriod = budgetPeriod;
    requesting = true;
    if (!silent) setState(() { loading = true; error = null; });
    final client = SolarClient(address!);
    String? endpoint;
    var fetchedBattery = false;
    if (page == 1) endpoint = 'api/report?period=$selectedPeriod';
    if (page == 2 && !(silent && selectedBudgetPeriod != 'month' && reportCache[selectedBudgetPeriod] != null)) endpoint = 'api/report?period=$selectedBudgetPeriod';
    if (page == 3) endpoint = 'api/report?period=year&summary=1';
    if (page == 4) {
      if (shouldFetchBattery(hasData: battery != null, updatedAt: batteryUpdated, now: DateTime.now(), silent: silent, preferCache: preferCache)) { endpoint = 'api/battery-full'; fetchedBattery = true; }
    }
    if (page == 6) endpoint = 'api/settings';
    final requests = startDashboardRequests(client, endpoint: endpoint, timeout: page == 4 ? const Duration(seconds:90) : page == 2 ? const Duration(seconds:60) : const Duration(seconds:25), cached: page == 4 ? battery : page == 2 ? reportCache[selectedBudgetPeriod] : null);
    try {
      final live = await requests.live;
      if (!mounted || ticket != generation) return;
      if (live.error != null || live.data == null) {
        updateTemperature(null);
        setState(() { loading = false; statusReachable = false; error = 'Connexion ou données indisponibles. Vérifiez le Wi-Fi ou Tailscale. Les anciennes valeurs restent affichées.'; });
        return;
      }
      updateTemperature(live.data);
      setState(() { status = live.data; statusReachable = true; error = null; });
      final result = await requests.details;
      if (!mounted || ticket != generation) return;
      if (result.error != null) {
        setState(() { loading = false; error = page == 4 ? 'Mesures en direct reçues ; le bilan batterie est momentanément indisponible.${battery != null ? ' Les derniers cycles reçus restent affichés.' : ' Réessayez avec Actualiser.'}' : 'Mesures en direct reçues ; les données de cette page sont momentanément indisponibles.${report != null || (page == 6 && settings != null) ? ' Les dernières données reçues restent affichées.' : ''}'; });
        return;
      }
      final other = result.data;
      setState(() {
        if (page == 3) annualReportState = other;
        if (page >= 1 && page <= 3 && !(page == 3 && other?['pending'] == true)) { report = other; if (other != null) reportCache[page == 1 ? selectedPeriod : page == 2 ? selectedBudgetPeriod : 'year'] = other; }
        if (page == 4) {
          if (other?['pending'] == true && battery != null && (battery?['days'] as List?)?.isNotEmpty == true) {
            battery = {...battery!, 'pending': true, 'refreshing': other?['refreshing'], 'refresh_failed': other?['refresh_failed']};
          } else { battery = other; }
          if (fetchedBattery) batteryUpdated = other?['pending'] == true || other?['refreshing'] == true || other?['stale'] == true || other?['refresh_failed'] == true ? null : DateTime.tryParse('${other?['updated_at'] ?? ''}') ?? DateTime.now();
        }
        if (page == 6) { settings = other; settingsUpdated = DateTime.now(); }
        loading = false; error = null;
      });
    } finally { if (ticket == generation) requesting = false; }
  }

  Future<void> refreshLiveDuringBattery() async {
    if (pollingLive || address == null) return;
    pollingLive = true;
    final ticket = generation, base = address!;
    try {
      final live = await SolarClient(base).get('api/status');
      if (!mounted || ticket != generation || selected != 4) return;
      updateTemperature(live);
      setState(() { status = live; statusReachable = true; });
    } catch (_) {
      if (!mounted || ticket != generation || selected != 4) return;
      updateTemperature(null);
      setState(() { statusReachable = false; });
    } finally { pollingLive = false; }
  }

  void select(int index) { setState(() { selected = index; if (index >= 1 && index <= 3) lastBilan = index; report = index == 1 ? reportCache[period] : index == 2 ? reportCache[budgetPeriod] : index == 3 ? reportCache['year'] : null; }); refresh(preferCache: true); }
  List get displayedChartHistory => chartPeriod == 'today'
      ? (status?['history'] is List ? status!['history'] as List : const [])
      : chartHistory ?? const [];
  Future<void> changeChartPeriod(String value) async {
    if (value == chartPeriod && !chartLoading) return;
    if (value == 'today') { setState(() { chartPeriod = value; chartHistory = null; chartError = null; chartLoading = false; }); return; }
    if (demo) { setState(() { chartPeriod = value; chartHistory = demoStatus()['history'] as List; chartError = null; chartLoading = false; }); return; }
    if (address == null) return;
    final base = address!;
    setState(() { chartPeriod = value; chartHistory = null; chartError = null; chartLoading = true; });
    try {
      final response = await SolarClient(base).get('api/report?period=$value');
      if (!mounted || address != base || chartPeriod != value) return;
      final history = response['history'];
      setState(() { chartHistory = history is List ? history : const []; chartLoading = false; });
    } catch (_) {
      if (!mounted || address != base || chartPeriod != value) return;
      setState(() { chartLoading = false; chartError = 'Historique d’hier indisponible. Réessayez avec Actualiser.'; });
    }
  }
  Json get current => status?['current'] is Map<String, dynamic> ? status!['current'] : {};
  String freshness() {
    final stamp = DateTime.tryParse('${current['timestamp'] ?? ''}');
    if (stamp == null) return 'En attente de mesure';
    final age = DateTime.now().difference(stamp).inSeconds;
    if (age > 90) return 'Mesure ancienne · ${stamp.toLocal().toString().substring(0, 19)}';
    return 'Mesure reçue · ${stamp.toLocal().toString().substring(11, 19)}';
  }
  bool get isMacApp => defaultTargetPlatform == TargetPlatform.macOS;
  @override Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('☀ Mon solaire'), actions: [
      IconButton(tooltip: 'Actualiser', onPressed: () => refresh(), icon: const Icon(Icons.refresh)),
      PopupMenuButton<String>(onSelected: (v) { if (v == 'address') changeAddress(); if (v == 'demo') { setState(() => demo = true); refresh(); } }, itemBuilder: (_) => [
        if (!isMacApp) const PopupMenuItem(enabled: false, child: Text('Version mobile 0.1.19')),
        const PopupMenuItem(value: 'address', child: Text('Adresse du Raspberry')),
        const PopupMenuItem(value: 'demo', child: Text('Mode démonstration')),
      ]),
    ]),
    body: LayoutBuilder(builder: (context, constraints) {
      final wide = constraints.maxWidth >= 700;
      return Row(children: [
      Expanded(child:Column(children: [
      if (demo) banner('Démonstration · données fictives', gold),
      if (loading) const LoadingNotice(),
      if (error != null) banner(error!, gold),
      if (!isMacApp && selected >= 1 && selected <= 3) Padding(padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4), child: Wrap(alignment: WrapAlignment.center, spacing: 8, runSpacing: 4, children: [for (var i = 1; i <= 3; i++) ChoiceChip(label: Text(pages[i]), selected: selected == i, onSelected: (_) => select(i))])),
      Expanded(child: Center(child:ConstrainedBox(constraints:const BoxConstraints(maxWidth:1050),child:address == null && !demo ? welcome() : RefreshIndicator(onRefresh: refresh, child: ListView(key: ValueKey(selected), padding: const EdgeInsets.all(16), children: [
        Text(!isMacApp && selected >= 1 && selected <= 3 ? 'Bilans' : pages[selected], style: Theme.of(context).textTheme.headlineMedium?.copyWith(color: const Color(0xffedf4ff), fontWeight: FontWeight.w700, letterSpacing: -.5)), const SizedBox(height: 12),
        if (selected == 0) ...direct(),
        if (selected == 1) ...reportView(),
        if (selected == 2) ...budgetView(),
        if (selected == 3) ...annualView(),
        if (selected == 4) ...batteryView(),
        if (selected == 5) ...panelsView(),
        if (selected == 6) ...devicesView(),
      ]))))),
      if (isMacApp) SafeArea(top: false, child: Row(key: const ValueKey('navigation-bas'), children: List.generate(wide ? pages.length : 5, (i) {
        final more = !wide && i == 4;
        final active = more ? selected >= 4 : selected == i;
        return Expanded(child: TextButton(onPressed: more ? () => showMorePages(context) : () => select(i), style: TextButton.styleFrom(foregroundColor: active ? green : const Color(0xffa6bad1), backgroundColor: active ? const Color(0xff163332) : Colors.transparent, shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)), padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 2)), child: Column(mainAxisSize: MainAxisSize.min, children: [Icon(more ? Icons.more_horiz : icons[i], size: 19), Text(more ? 'Plus' : pages[i], maxLines: 2, textAlign: TextAlign.center, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 11))])));
      }))) else SafeArea(top: false, child: Row(key: const ValueKey('navigation-bas'), children: [
        for (final item in [(0, 'Direct', Icons.home_outlined), (4, 'Batterie', Icons.battery_charging_full), (5, 'Panneaux', Icons.solar_power), (1, 'Bilans', Icons.calendar_month), (6, 'Équipements', Icons.settings)])
          Expanded(child: TextButton(onPressed: () => select(item.$1 == 1 ? lastBilan : item.$1), style: TextButton.styleFrom(foregroundColor: (item.$1 == 1 ? selected >= 1 && selected <= 3 : selected == item.$1) ? green : const Color(0xffa6bad1), backgroundColor: (item.$1 == 1 ? selected >= 1 && selected <= 3 : selected == item.$1) ? const Color(0xff163332) : Colors.transparent, padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 2), shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12))), child: Column(mainAxisSize: MainAxisSize.min, children: [Icon(item.$3, size: 19), FittedBox(fit: BoxFit.scaleDown, child: Text(item.$2, maxLines: 1, style: const TextStyle(fontSize: 11)))]))),
      ])),
    ]))]);
    }),
  );
  void showMorePages(BuildContext context) => showModalBottomSheet<void>(context: context, showDragHandle: true, builder: (sheet) => SafeArea(child: Column(mainAxisSize: MainAxisSize.min, children: [for (var i = 4; i < pages.length; i++) ListTile(leading: Icon(icons[i]), title: Text(pages[i]), selected: selected == i, onTap: () { Navigator.pop(sheet); select(i); })])));
  Widget banner(String text, Color color) => Container(width: double.infinity, padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8), color: color.withValues(alpha: .14), child: Text(text, style: TextStyle(color: color)));
  Widget welcome() => Center(child: Padding(padding: const EdgeInsets.all(24), child: Column(mainAxisSize: MainAxisSize.min, children: [const Icon(Icons.solar_power, size: 64, color: gold), const SizedBox(height: 20), const Text('Connectez votre Raspberry ou découvrez l’application en mode démonstration.', textAlign: TextAlign.center), const SizedBox(height: 18), FilledButton(onPressed: changeAddress, child: const Text('Adresse du Raspberry')), TextButton(onPressed: () { setState(() => demo = true); refresh(); }, child: const Text('Essayer la démonstration'))])));
  Widget box(String title, List<Widget> children) {
    final lower = title.toLowerCase();
    final accent = lower.contains('batterie') || lower.contains('plein') ? lavender : lower.contains('edf') || lower.contains('coût') || lower.contains('budget') ? gold : lower.contains('équipement') || lower.contains('installation') || lower.contains('mesure') ? blue : green;
    return Container(margin: const EdgeInsets.symmetric(vertical: 7), decoration: BoxDecoration(
      border: Border.all(color: line), borderRadius: BorderRadius.circular(20),
      gradient: const LinearGradient(begin: Alignment.topLeft, end: Alignment.bottomRight, colors: [Color(0xff15263a), panel]),
    ), child: ClipRRect(borderRadius: BorderRadius.circular(19), child: Container(
      decoration: BoxDecoration(border: Border(top: BorderSide(color: accent, width: 3))),
      padding: const EdgeInsets.fromLTRB(16, 15, 16, 16),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [Text(title, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700, color: Color(0xffedf4ff))), const SizedBox(height: 8), ...children]),
    )));
  }
  Widget row(String label, String value, {Color? color, Color? labelColor}) => Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Row(children: [Expanded(child: Text(label, style:TextStyle(color:labelColor))), const SizedBox(width: 8), Flexible(child: Text(value, textAlign: TextAlign.end, style: TextStyle(fontWeight: FontWeight.bold, fontSize: 17, color: color)))]));
  List<Widget> batteryFlowRows(Map c) {
    final charging=batteryFlowColor(c,'battery_ac_charge_w',DateTime.now(),connected:statusReachable), discharging=batteryFlowColor(c,'battery_ac_discharge_w',DateTime.now(),connected:statusReachable);
    return [row('Niveau',number(c['battery_soc_pct'],'%')),row('Charge',number(c['battery_ac_charge_w'],'W'),color:charging,labelColor:charging),row('Décharge',number(c['battery_ac_discharge_w'],'W'),color:discharging,labelColor:discharging)];
  }
  Widget info(String text) => Padding(padding: const EdgeInsets.symmetric(vertical: 7), child: Text(text, style: TextStyle(color: Colors.blueGrey[200])));
  Widget details(String text) => Align(alignment: Alignment.centerLeft, child: TextButton.icon(onPressed: () => showDialog<void>(context: context, builder: (dialog) => AlertDialog(title: const Text('Informations'), content: SingleChildScrollView(child: Text(text)), actions: [TextButton(onPressed: () => Navigator.pop(dialog), child: const Text('Fermer'))])), icon: const Icon(Icons.info_outline, size: 18), label: const Text('Informations')));
  List<Widget> direct() { final c = current; return [
    info(freshness()),
    if (c['surplus_simulation'] is Map) automationCard(c['surplus_simulation'] as Map),
    box('La maison en direct', [info('Affichage actualisé environ toutes les 5 secondes. La fréquence des mesures dépend de chaque appareil.'), row(c['production_partial'] == true ? 'Production solaire partielle' : 'Production solaire', number(c['display_production_w'] ?? c['production_w'], 'W'), color: green), if(c['production_partial'] == true) info('Une source de production est indisponible ; le total réel est inconnu.'), row(c['consumption_partial'] == true ? 'Maison · estimation partielle' : 'Maison', number(c['display_consumption_w'] ?? c['consumption_w'], 'W'), color: blue), if(c['consumption_partial'] == true) info('Calcul avec les panneaux mesurés ; la production du cabanon est inconnue.'), row('Acheté au réseau', number(c['import_w'], 'W')), row('Envoyé au réseau', number(c['export_w'], 'W'), color: gold)]),
    if (c['battery_enabled'] == true) box('Batterie', batteryFlowRows(c)),
    if (status?['history'] is List || chartPeriod == 'yesterday') box('Évolution des mesures', [EnergyChart(history:displayedChartHistory, period:chartPeriod, onPeriodChanged:changeChartPeriod, loading:chartLoading, periodError:chartError)]),
  ]; }
  Widget automationCard(Map control) {
    final active = control['commands_enabled'];
    final waiting = active == true && (control['write_hold'] == true || (control['hold_remaining_s'] is num && control['hold_remaining_s'] > 0));
    final stateColor = active is! bool || !statusReachable ? Colors.blueGrey : !active ? dischargeRed : waiting ? gold : green;
    final stateLabel = active is! bool || !statusReachable ? 'État indisponible' : !active ? 'Gestion désactivée' : waiting ? 'Gestion activée · en attente' : 'Gestion activée';
    return box('Gestion automatique du surplus', [
      Padding(padding: const EdgeInsets.symmetric(vertical: 7), child: Text(stateLabel, style: TextStyle(color: stateColor, fontWeight: FontWeight.bold))),
      if (waiting && statusReachable && control['hold_remaining_s'] is num && (control['hold_remaining_s'] as num).isFinite && control['hold_remaining_s'] > 0) DtuWaitIndicator(remainingSeconds: (control['hold_remaining_s'] as num).ceil()),
      if (surplusReason(control, current, DateTime.now(), connected: statusReachable).isNotEmpty) info(surplusReason(control, current, DateTime.now(), connected: statusReachable)),
      if (!demo && address != null && active is bool && statusReachable) OutlinedButton(onPressed: () async {
        final target = !active;
        final confirmed = await showDialog<bool>(context: context, builder: (dialog) => AlertDialog(title: Text(target ? 'Activer la gestion automatique ?' : 'Désactiver la gestion automatique ?'), content: const Text('Cette commande agit sur la régulation des panneaux.'), actions: [TextButton(onPressed: () => Navigator.pop(dialog, false), child: const Text('Annuler')), FilledButton(onPressed: () => Navigator.pop(dialog, true), child: const Text('Confirmer'))]));
        if (confirmed != true || !mounted || address == null) return;
        try { await SolarClient(address!).action('surplus_control', {'enabled': target}); if (!mounted) return; ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Commande acceptée. Vérification de l’état…'))); await refresh(); }
        catch (e) { if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Commande non confirmée : $e'))); }
      }, style: OutlinedButton.styleFrom(foregroundColor: active ? dischargeRed : green, side: BorderSide(color: active ? dischargeRed : green)), child: Text(active ? 'Désactiver la gestion' : 'Activer la gestion')),
      if (demo) info('Commande indisponible en démonstration.'),
    ]);
  }
  List<Widget> reportView() {
    final d=report??{}, billing=d['billing'] is Map ? d['billing'] as Map : {}, from=dateAndTime(d['from_time']), to=dateAndTime(d['to_time']);
    final productionNote=d['production_complete'] == true ? 'Total des installations mesurées' : d['production_complete'] == false ? 'Production partielle ou source unique' : 'État de la production indisponible';
    final now = DateTime.now();
    final today = DateTime(now.year, now.month, now.day);
    final previousDays = List.generate(5, (i) => DateTime(today.year, today.month, today.day - i - 2));
    return [
      if (loading && report != null) info('Dernier bilan chargé · actualisation en cours…'),
      DropdownButton<String>(value:period,isExpanded:true,items:[const DropdownMenuItem(value:'today',child:Text('Aujourd’hui')),const DropdownMenuItem(value:'yesterday',child:Text('Hier')),const DropdownMenuItem(value:'week',child:Text('7 jours')), ...previousDays.map((day) { final date = day.toIso8601String().substring(0,10); return DropdownMenuItem(value:'day:$date',child:Text(shortDate(date) ?? date)); }),const DropdownMenuItem(value:'month',child:Text('Ce mois')),const DropdownMenuItem(value:'year',child:Text('Cette année'))],onChanged:(v){if(v!=null){setState((){period=v;report=reportCache[v];});refresh(preferCache: true);}}),
      if(from != null && to != null) info('Du $from au $to'),
      if (period == 'week' && d['daily'] is List) ...[
        info('Comparaison jour par jour · selon les relevés disponibles'),
        for (final item in (d['daily'] as List).whereType<Map>()) box(shortDate(item['date']?.toString()) ?? 'Jour', [
          row('Production solaire',number(item['production_kwh'],'kWh',decimals:2),color:green),
          row('4 panneaux maison',number(item['production_maison_kwh'],'kWh',decimals:2)),
          row('2 panneaux cabanon',number(item['production_cabanon_kwh'],'kWh',decimals:2)),
          row('Consommation maison',number(item['consumption_kwh'],'kWh',decimals:2),color:blue),
          row('Envoyé à EDF',number(item['export_kwh'],'kWh',decimals:2),color:gold),
        ]),
      ],
      box('Énergie',[
        row('Production solaire',number(d['production_kwh'],'kWh',decimals:2),color:green), info(productionNote),
        row('4 panneaux maison',number(d['production_maison_kwh'],'kWh',decimals:2)),
        row('2 panneaux cabanon',number(d['production_cabanon_kwh'],'kWh',decimals:2)),
        row('Consommation maison',number(d['consumption_kwh'],'kWh',decimals:2),color:blue),
        row('Envoyé à EDF',number(d['export_kwh'],'kWh',decimals:2),color:gold),
        row('Acheté à EDF',number(billing['import_kwh'],'kWh',decimals:2)), info('Achats calculés à partir des index Linky HP + HC.'),
      ]),
      box('Coût EDF',[
        row('Énergie achetée',number(d['energy_cost'],'€',decimals:2)),
        row('Abonnement',number(d['subscription'],'€',decimals:2)),
        row('Total',number(d['total_cost'],'€',decimals:2)),
      ]),
      box('Énergie batterie sur la période',[
        info('Mesures AC, pas le niveau de batterie.'),
        row('Énergie chargée',number(d['battery_charge_kwh'],'kWh',decimals:2)),
        row('Énergie déchargée',number(d['battery_discharge_kwh'],'kWh',decimals:2)),
        details(from != null && to != null ? 'Ces kWh sont calculés à partir des puissances mesurées entre le $from et le $to. Ils ne représentent pas la différence de pourcentage de la batterie ; les pauses et trous de mesure sont exclus.' : 'Ces kWh proviennent des puissances mesurées. Les pauses et trous de mesure sont exclus.'),
      ]),
    ];
  }
  List<Widget> budgetView() { final d=report??{}, b=d['billing'] is Map ? d['billing'] as Map : {}, month=monthYear(budgetMonth.toIso8601String()), start=shortDate(d['from_time']), end=shortDate(d['to_time']), now=DateTime.now(), historical=budgetMonth.year != now.year || budgetMonth.month != now.month; return [Row(children: [IconButton(tooltip: 'Mois précédent', onPressed: () => changeBudgetMonth(-1), icon: const Icon(Icons.chevron_left)), Expanded(child: Center(child: Text(month ?? '', style: Theme.of(context).textTheme.titleLarge))), IconButton(tooltip: 'Mois suivant', onPressed: historical ? () => changeBudgetMonth(1) : null, icon: const Icon(Icons.chevron_right))]), if(historical) info('Historique selon les relevés disponibles. Les montants utilisent les tarifs actuellement enregistrés.'), if(start != null && end != null) info('Période : du $start au $end'), box(month == null ? 'Budget du mois' : 'Budget de $month', [row('Consommation maison', number(d['consumption_kwh'], 'kWh', decimals: 2), color: blue), row('Achat heures pleines', number(b['hp_kwh'], 'kWh', decimals: 2)), row('Achat heures creuses', number(b['hc_kwh'], 'kWh', decimals: 2)), row('Abonnement', number(d['subscription'], '€', decimals: 2)), row('Total', number(d['total_cost'], '€', decimals: 2), color: lavender)]), box('Solaire et batterie', [row('Production', number(d['production_kwh'], 'kWh', decimals: 2), color: green), row('Injection', number(d['export_kwh'], 'kWh', decimals: 2), color: gold), row('Énergie locale', number(d['local_energy_kwh'], 'kWh', decimals: 2), color: green), row('Charge batterie', number(d['battery_charge_kwh'], 'kWh', decimals: 2), color: green), row('Décharge batterie', number(d['battery_discharge_kwh'], 'kWh', decimals: 2), color: dischargeRed)])]; }
  List<Widget> annualView() {
    final pending = annualReportState?['pending'] == true;
    final failed = annualReportState?['refresh_failed'] == true;
    if (report == null && (pending || loading || requesting)) return [info(failed ? 'Bilan annuel temporairement indisponible. Nouvelle tentative automatique.' : 'Préparation du bilan annuel…')];
    final d=report??{}, r=d['annual_real_readings'] is Map ? d['annual_real_readings'] as Map : {}, start=shortDate(r['start']), end=shortDate(r['as_of']) ?? shortDate(d['to_time']);
    final summary=calculateAnnualSummary(d,now:DateTime.now());
    final batteryStart=shortDate(r['battery_start']);
    final comparison = r['edf_comparison'] is Map ? r['edf_comparison'] as Map : const {};
    final comparisonDate = shortDate(comparison['through']);
    final comparisonYear = comparison['reference_year'];
    return [
      if(failed) info('Actualisation indisponible · dernier bilan conservé${dateAndTime(d['updated_at']) != null ? ' du ${dateAndTime(d['updated_at'])}' : ''}.') else if(pending || annualReportState?['refreshing'] == true || annualReportState?['stale'] == true) info('Actualisation du bilan annuel en cours${dateAndTime(d['updated_at']) != null ? ' · bilan du ${dateAndTime(d['updated_at'])}' : ''}.'),
      info(start != null ? 'Relevés cumulés depuis le $start${end != null ? ' jusqu’au $end' : ''}.' : 'Période des relevés annuels non renseignée.'),
      if (shortDate(r['import_from']) != null) info('Achats EDF depuis le ${shortDate(r['import_from'])}${dateAndTime(r['import_observed_at']) != null ? ' · dernier index ${dateAndTime(r['import_observed_at'])}' : ''}.'),
      box('EDF · achats et coût', [row('Achat EDF total · HP + HC',number(summary.importKwh,'kWh',decimals:2),color:gold),row('Achat heures pleines',number(r['hp_kwh'],'kWh',decimals:2)),row('Achat heures creuses',number(r['hc_kwh'],'kWh',decimals:2)),row('Coût énergie · hors abonnement',number(summary.energyCost,'€',decimals:2)),row('Abonnement sur la période',number(summary.subscription,'€',decimals:2)),row('Coût EDF global · abonnement inclus',number(summary.totalCost,'€',decimals:2),color:gold)]),
      box('Solaire · production et économies', [row('Production solaire',number(r['production_kwh'],'kWh',decimals:2)),row('Injection EDF',number(r['export_kwh'],'kWh',decimals:2)),row('Charge batterie',number(r['battery_charge_kwh'],'kWh',decimals:2)),row('Décharge batterie',number(r['battery_discharge_kwh'],'kWh',decimals:2)),row('Économie batterie · 0,20 €/kWh',number(summary.batterySaving,'€',decimals:2))]),
      box('Comparaison EDF', [
        if (comparisonDate != null && comparisonYear is int) ...[
          info('Du 1er janvier au $comparisonDate, comparé à la même période en $comparisonYear.'),
          row('Économie EDF estimée', number(comparison['cost_reduction_eur'],'€',decimals:2), color:green),
          row('Baisse des achats EDF', number(comparison['energy_reduction_kwh'],'kWh',decimals:0)),
          if (comparison['estimated_periods'] is List && (comparison['estimated_periods'] as List).isNotEmpty) info('Certains relevés EDF ne proviennent pas de mesures directes.'),
          details(comparison['calculation'] == 'closed_days_linky_edf' ? 'Comparaison actualisée au dernier jour complet. ${comparison['cost_note'] ?? ''} Elle ne mesure pas à elle seule l’économie solaire.' : 'Données EDF arrêtées à la date indiquée ; cette comparaison ne s’actualise pas encore automatiquement et ne mesure pas à elle seule l’économie solaire.'),
        ] else info('Comparaison EDF non renseignée : les périodes de référence doivent être identiques.'),
      ]),
      if(batteryStart != null) info('Mise en service de la batterie : $batteryStart.'),
    ];
  }
  List<Widget> batteryView() {
    final days = battery?['days'] is List ? (battery!['days'] as List).whereType<Map>().where((d) => d['date'] is String).toList() : <Map>[];
    final matching = days.where((day) => day['date'] == selectedCycleDay).toList();
    final chosen = matching.isNotEmpty ? matching.first : days.isNotEmpty ? days.first : null;
    final cycle = chosen == null ? null : summarizeCycle(chosen, current, DateTime.now());
    return [
      BatteryLevelCard(current: current, connected: statusReachable || demo),
      box('Batterie en direct', batteryFlowRows(current)),
      box('Du plein au lendemain', [
        if (battery?['refresh_failed'] == true) info(cycle == null ? 'Bilan temporairement indisponible. Nouvelle tentative automatique.' : 'Actualisation du bilan indisponible ; les dernières données reçues restent affichées.') else if (battery?['pending'] == true && cycle != null) info('Recalcul du bilan en cours ; les dernières données restent affichées.') else if ((battery?['stale'] == true || battery?['refreshing'] == true) && cycle != null) info('Actualisation du bilan en cours · données du ${dateAndTime(battery?['updated_at']) ?? 'dernier relevé'}.'),
        if (cycle == null && battery?['refresh_failed'] != true) info(loading || requesting || battery?['pending'] == true ? 'Préparation du bilan batterie…' : battery == null ? 'Bilan non chargé. Appuyez sur Actualiser pour réessayer.' : 'Aucun cycle enregistré.') else if (cycle != null) ...[
          DropdownButton<String>(isExpanded:true, value:cycle.day, items:days.map((d)=>DropdownMenuItem<String>(value:d['date'] as String, child:Text('${shortDate(d['date']) ?? d['date']}${d['ongoing'] == true ? ' · en cours' : ''}'))).toList(), onChanged:(value)=>setState(()=>selectedCycleDay=value)),
          info(cycle.status), if (cycle.explanation.isNotEmpty) details(cycle.explanation),
          row('Début de charge du jour', cycle.chargeStart), row('Niveau au début de la charge', cycle.chargeStartSoc), row('Fin de charge batterie', cycle.chargeEnd), row('Niveau au début de la décharge', cycle.startSoc), row('Batterie prend le relais', cycle.dischargeStart), row('Fin de décharge batterie', cycle.dischargeEnd), row('Niveau à la fin de la décharge', cycle.endSoc), row(cycle.durationLabel, cycle.dischargeDuration), row('Fin solaire (< 10 W)', cycle.solarEnd), row('Recharge au prochain ensoleillement', cycle.recharge),
          details('Fin solaire confirmée après 30 min ; arrêt de décharge confirmé après 2 min. Pauses et trous exclus de la durée.'),
          row('Surplus après plein', cycle.surplus),
        ],
        if (days.isNotEmpty) ExpansionTile(tilePadding:EdgeInsets.zero, title:const Text('Historique des cycles',style:TextStyle(fontSize:14)), children:[for(final day in days.take(14)) ListTile(dense:true,title:Text(shortDate(day['date']) ?? '${day['date']}'),trailing:const Icon(Icons.chevron_right),onTap:()=>setState(()=>selectedCycleDay=day['date'] as String))]),
      ]),
    ];
  }
  List<Widget> panelsView() {
    final readings = solarPanelReadings(current,DateTime.now(),connectionOk:error == null);
    Widget grid(Iterable<SolarPanelReading> panels) => GridView.count(crossAxisCount:2, mainAxisSpacing:10, crossAxisSpacing:10, mainAxisExtent:180, shrinkWrap:true, physics:const NeverScrollableScrollPhysics(), children:[for(final panel in panels) SolarPanelTile(reading:panel)]);
    return [box('Panneaux solaires', [info('Maison · 4 panneaux'),grid(readings.where((p)=>p.group=='Maison')),info('Cabanon · 2 panneaux'),grid(readings.where((p)=>p.group=='Cabanon')),details('Un tiret signifie que la mesure du panneau est indisponible : il ne permet pas de confirmer si le panneau produit.\n\nSans soleil, les panneaux du cabanon ne produisent plus et leur DTU peut cesser de transmettre : aucune mesure n’est alors reçue.\n\nSi les mesures restent absentes alors que les panneaux sont ensoleillés, une panne ou un problème de communication est possible. Vérifiez le DTU, son alimentation et sa connexion.')])];
  }
  List<Widget> devicesView() {
    if (settings == null) return [TemperatureBar(temperature: liveTemperature), info(loading ? 'Chargement des équipements…' : 'État des équipements indisponible.')];
    final timestamp = DateTime.tryParse('${current['timestamp'] ?? ''}');
    final fresh = error == null && timestamp != null && DateTime.now().difference(timestamp).inSeconds.abs() <= 90 && settingsUpdated != null && DateTime.now().difference(settingsUpdated!).inSeconds <= 60;
    final devices = equipmentList(settings!, current, fresh: fresh, now: DateTime.now());
    const groups = ['Installation maison', 'Installation cabanon', 'Équipement commun'];
    Color statusColor(EquipmentHealth health) => switch (health) { EquipmentHealth.online => green, EquipmentHealth.offline => const Color(0xffff8797), EquipmentHealth.warning || EquipmentHealth.waiting => gold, EquipmentHealth.disabled => Colors.blueGrey };
    return [TemperatureBar(temperature: liveTemperature), info(fresh ? 'État actualisé automatiquement' : 'Les états ne sont pas à jour.'), for (final group in groups) box(group, [for (final device in devices.where((d) => d.group == group)) Padding(padding: const EdgeInsets.symmetric(vertical: 9), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [Icon(Icons.circle, size: 10, color: statusColor(device.health)), const SizedBox(width: 10), Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [Text(device.name, style: const TextStyle(fontWeight: FontWeight.w600)), if (device.detail.isNotEmpty) Text(device.detail, style: TextStyle(color: Colors.blueGrey[200], fontSize: 12)), Text(device.status, style: TextStyle(color: statusColor(device.health)))]))]))]), if (!demo && address != null) OutlinedButton(onPressed: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => EquipmentSettingsPage(base: address!, initial: settings!, temperature: liveTemperature))), child: const Text('Modifier les adresses IP et les réglages')), if (!demo && address != null) RebootCard(base: address!, passwordEnabled: settings!['settings_password_enabled'] == true), if (demo) info('Réglages indisponibles en démonstration.')];
  }
}

class DtuWaitIndicator extends StatefulWidget {
  const DtuWaitIndicator({super.key, required this.remainingSeconds});
  final int remainingSeconds;
  @override State<DtuWaitIndicator> createState() => _DtuWaitIndicatorState();
}
class _DtuWaitIndicatorState extends State<DtuWaitIndicator> {
  Timer? timer;
  late DateTime until;
  late int durationSeconds;
  int tick = 0;
  @override void initState() { super.initState(); updateDeadline(); timer = Timer.periodic(const Duration(seconds: 1), (_) { if (mounted) setState(() => tick++); }); }
  @override void didUpdateWidget(covariant DtuWaitIndicator oldWidget) { super.didUpdateWidget(oldWidget); if (oldWidget.remainingSeconds != widget.remainingSeconds) updateDeadline(); }
  void updateDeadline() { durationSeconds = widget.remainingSeconds > 60 ? 120 : 60; until = DateTime.now().add(Duration(seconds: widget.remainingSeconds)); }
  @override void dispose() { timer?.cancel(); super.dispose(); }
  @override Widget build(BuildContext context) {
    final remaining = (until.difference(DateTime.now()).inMilliseconds / 1000).ceil().clamp(0, durationSeconds);
    return Container(key: const ValueKey('dtu-validation'), margin: const EdgeInsets.symmetric(vertical: 8), padding: const EdgeInsets.all(12), decoration: BoxDecoration(color: const Color(0xff34270c), border: Border.all(color: gold), borderRadius: BorderRadius.circular(12)), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [Container(padding: const EdgeInsets.all(8), decoration: BoxDecoration(border: Border.all(color: gold, width: 2), borderRadius: BorderRadius.circular(8)), child: Column(children: [const Text('DTU Pro-S', style: TextStyle(color: gold, fontWeight: FontWeight.bold)), const SizedBox(height: 6), Row(children: List.generate(4, (i) => Container(width: 9, height: 6, margin: const EdgeInsets.symmetric(horizontal: 3), decoration: BoxDecoration(color: (tick + i) % 4 == 0 ? Colors.blueGrey : green, borderRadius: BorderRadius.circular(4)))))])), const SizedBox(width: 12), Expanded(child: Text(remaining > 0 ? '$remaining s' : 'Vérification…', style: const TextStyle(color: gold, fontSize: 25, fontWeight: FontWeight.bold)))]),
      const SizedBox(height: 8), LinearProgressIndicator(value: 1 - remaining / durationSeconds, color: gold, backgroundColor: Colors.blueGrey.shade800),
      const SizedBox(height: 6), const Text('Reprise automatique après contrôle des mesures', style: TextStyle(fontSize: 12)),
    ]));
  }
}

class LoadingNotice extends StatelessWidget {
  const LoadingNotice({super.key});
  @override Widget build(BuildContext context) => Semantics(liveRegion: true, label: 'Chargement des données en cours', child: Container(
    width: double.infinity, padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10), color: blue.withValues(alpha: .12),
    child: const Row(children: [SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2, color: blue)), SizedBox(width: 12), Expanded(child: Text('Chargement des données…', style: TextStyle(color: blue)))]),
  ));
}

class TemperatureBar extends StatelessWidget {
  const TemperatureBar({super.key, required this.temperature});
  final ValueListenable<double?> temperature;
  @override Widget build(BuildContext context) => ValueListenableBuilder<double?>(valueListenable: temperature, builder: (context, value, _) => Container(
    key: const ValueKey('barre-temperature'),
    width: double.infinity,
    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
    decoration: const BoxDecoration(gradient: LinearGradient(colors: [Color(0xff123433), Color(0xff14263a)]), border: Border(bottom: BorderSide(color: Color(0xff30475f)))),
    child: Row(children: [const Expanded(child: Text('🌡 Température Raspberry Pi', style: TextStyle(fontSize: 14))), const SizedBox(width: 8), Text(number(value, '°C', decimals: 1), style: const TextStyle(fontWeight: FontWeight.bold))]),
  ));
}

class EquipmentSettingsPage extends StatefulWidget {
  const EquipmentSettingsPage({super.key, required this.base, required this.initial, required this.temperature});
  final Uri base;
  final Json initial;
  final ValueListenable<double?> temperature;
  @override State<EquipmentSettingsPage> createState() => _EquipmentSettingsPageState();
}
class _EquipmentSettingsPageState extends State<EquipmentSettingsPage> {
  static const names = {'linky':'Linky & Denky D4', 'shelly':'Shelly Pro EM', 'battery':'Batterie Zendure', 'shelly2':'Shelly EM Gen3', 'tp_link':'Nano-routeur TP-Link', 'tongou_relay':'Relais Tongou', 'hoymiles_proxy':'ESP32 proxy Bluetooth', 'esp_router':'ESP32 routeur Wi-Fi'};
  final hosts = <String, TextEditingController>{};
  final enabled = <String, bool>{};
  final password = TextEditingController();
  bool saving = false;
  @override void initState() { super.initState(); for (final key in names.keys) { final item = widget.initial[key] is Map ? widget.initial[key] as Map : {}; hosts[key] = TextEditingController(text: '${item['host'] ?? ''}'); enabled[key] = item['enabled'] == true; } }
  @override void dispose() { for (final c in hosts.values) { c.dispose(); } password.dispose(); super.dispose(); }
  Future<void> save() async {
    final shelly = widget.initial['shelly'], second = widget.initial['shelly2'];
    if (shelly is! Map || second is! Map || shelly['pv_reverse'] is! bool || shelly['grid_export_positive'] is! bool || second['reverse'] is! bool || widget.initial['production_complete'] is! bool) {
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Mise à jour du Raspberry nécessaire : réglages des pinces incomplets. Aucun changement envoyé.'))); return;
    }
    final devices = <String, dynamic>{};
    for (final key in names.keys) { final host = hosts[key]!.text.trim(); if ((enabled[key] == true && host.isEmpty) || host.length > 253 || host.contains(RegExp(r'\s'))) { ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Adresse invalide : ${names[key]}'))); return; } devices[key] = {'enabled': enabled[key], 'host': host}; }
    setState(() => saving = true);
    try {
      final latest = await SolarClient(widget.base).get('api/settings');
      for (final key in names.keys) {
        final before = widget.initial[key], after = latest[key];
        if (before is! Map || after is! Map || before['enabled'] != after['enabled'] || before['host'] != after['host']) throw Exception('Les réglages ont changé depuis l’ouverture. Revenez en arrière et rechargez.');
      }
      final freshShelly = latest['shelly'], freshSecond = latest['shelly2'];
      if (freshShelly is! Map || freshSecond is! Map || latest['production_complete'] != widget.initial['production_complete'] || freshShelly['pv_reverse'] != shelly['pv_reverse'] || freshShelly['grid_export_positive'] != shelly['grid_export_positive'] || freshSecond['reverse'] != second['reverse']) throw Exception('Les réglages ont changé depuis l’ouverture. Revenez en arrière et rechargez.');
      final result = await SolarClient(widget.base).action('settings', {'devices': devices, 'settings_password': password.text, 'production_complete': widget.initial['production_complete'], 'shelly_pv_reverse': shelly['pv_reverse'], 'shelly_grid_reverse': shelly['grid_export_positive'], 'shelly2_reverse': second['reverse']});
      if (!mounted) return; password.clear();
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(result['restart_required'] == true ? 'Enregistré. Redémarrage du service Raspberry nécessaire.' : 'Réglages enregistrés.')));
    } catch(e) { if (mounted) { password.clear(); ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Enregistrement non confirmé : $e'))); } }
    finally { if (mounted) setState(() => saving = false); }
  }
  @override Widget build(BuildContext context) => Scaffold(appBar: AppBar(title: const Text('Réglages des équipements')), body: Column(children: [TemperatureBar(temperature: widget.temperature), Expanded(child: ListView(padding: const EdgeInsets.all(16), children: [
    const Text('Les changements sont appliqués après redémarrage du service Raspberry.'),
    const Text('Une case cochée signifie que l’équipement est activé dans les réglages.'),
    if (widget.initial['wireless_interfaces'] is List)
      for (final item in widget.initial['wireless_interfaces'] as List)
        if (item is Map && '${item['interface'] ?? ''}'.toLowerCase() != 'wlan1') Card(child: ListTile(
          title: Text('${item['name'] ?? 'Liaison Wi-Fi'}'),
          subtitle: Text(item['connected'] == true ? 'Wi-Fi associé lors de l’ouverture' : 'Association Wi-Fi non confirmée'),
          leading: Icon(Icons.wifi, color: item['connected'] == true ? green : gold),
        )),
    for (final key in names.keys) Card(child: Padding(padding: const EdgeInsets.all(12), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [CheckboxListTile(contentPadding: EdgeInsets.zero, title: Text(names[key]!), value: enabled[key], onChanged: saving ? null : (v) => setState(() => enabled[key] = v == true)), TextField(controller: hosts[key], enabled: !saving, decoration: const InputDecoration(labelText: 'Adresse IP ou nom réseau'), autocorrect: false)]))),
    if (widget.initial['settings_password_enabled'] == true) TextField(controller: password, obscureText: true, enabled: !saving, decoration: const InputDecoration(labelText: 'Mot de passe des réglages')),
    const SizedBox(height: 12), FilledButton(onPressed: saving ? null : save, child: Text(saving ? 'Enregistrement…' : 'Enregistrer les réglages')),
    RebootCard(base: widget.base, passwordEnabled: widget.initial['settings_password_enabled'] == true),
  ]))]));
}

class RebootCard extends StatefulWidget {
  const RebootCard({super.key, required this.base, required this.passwordEnabled});
  final Uri base;
  final bool passwordEnabled;
  @override State<RebootCard> createState() => _RebootCardState();
}
class _RebootCardState extends State<RebootCard> {
  final password = TextEditingController();
  bool pending = false;
  String? message;
  @override void dispose() { password.dispose(); super.dispose(); }
  Future<void> reboot() async {
    if (password.text.isEmpty) { setState(() => message = 'Saisissez le mot de passe de redémarrage.'); return; }
    final confirmed = await showDialog<bool>(context: context, builder: (dialog) => AlertDialog(title: const Text('Redémarrer le Raspberry Pi ?'), content: const Text('Le suivi sera temporairement interrompu.'), actions: [TextButton(onPressed: () => Navigator.pop(dialog, false), child: const Text('Annuler')), FilledButton(onPressed: () => Navigator.pop(dialog, true), child: const Text('Redémarrer'))]));
    if (confirmed != true || !mounted) return;
    final entered = password.text;
    password.clear();
    setState(() { pending = true; message = 'Envoi de la demande…'; });
    try {
      final result = await SolarClient(widget.base).action('raspberry_reboot', {'password': entered});
      if (!mounted) return;
      setState(() => message = result['ok'] == true ? 'Redémarrage demandé. Le tableau sera indisponible pendant quelques instants ; actualisez ensuite.' : 'Réponse non confirmée. Vérifiez si le Raspberry redémarre.');
    } catch(e) { if (mounted) setState(() => message = 'Résultat non confirmé : $e. Vérifiez si le Raspberry redémarre.'); }
    finally { if (mounted) setState(() => pending = false); }
  }
  @override Widget build(BuildContext context) => Card(child: Padding(padding: const EdgeInsets.all(16), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    const Text('Redémarrage manuel', style: TextStyle(fontSize: 18, fontWeight: FontWeight.bold)),
    const SizedBox(height: 8),
    const Text('Redémarre le Raspberry Pi ; le suivi sera temporairement indisponible.'),
    if (!widget.passwordEnabled) const Text('Configurez d’abord un mot de passe des réglages dans le tableau du Raspberry.') else ...[
      TextField(controller: password, obscureText: true, enabled: !pending, decoration: const InputDecoration(labelText: 'Mot de passe de redémarrage')),
      const SizedBox(height: 8), OutlinedButton(onPressed: pending ? null : reboot, child: const Text('Redémarrer le Raspberry Pi')),
    ],
    if (message != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(message!)),
  ])));
}

class AddressDialog extends StatefulWidget {
  const AddressDialog({super.key, required this.initialAddress});
  final String initialAddress;
  @override State<AddressDialog> createState() => _AddressDialogState();
}

class _AddressDialogState extends State<AddressDialog> {
  late final TextEditingController controller;
  @override void initState() { super.initState(); controller = TextEditingController(text: widget.initialAddress); }
  @override void dispose() { controller.dispose(); super.dispose(); }
  @override Widget build(BuildContext context) => AlertDialog(
    title: const Text('Adresse du Raspberry'),
    content: TextField(controller: controller, keyboardType: TextInputType.url, autocorrect: false,
      decoration: const InputDecoration(hintText: 'http://adresse-du-raspberry:8765', helperText: 'Wi-Fi local ou VPN privé')),
    actions: [TextButton(onPressed: () => Navigator.pop(context), child: const Text('Annuler')),
      FilledButton(onPressed: () => Navigator.pop(context, controller.text), child: const Text('Connecter'))],
  );
}

class BatteryLevelCard extends StatelessWidget {
  const BatteryLevelCard({super.key, required this.current, required this.connected});
  final Map current;
  final bool connected;

  @override Widget build(BuildContext context) {
    final raw = current['battery_soc_pct'];
    final level = raw is num && raw.isFinite && raw >= 0 && raw <= 100 ? raw.toDouble() : null;
    final stamp = current['battery_timestamp'];
    final fresh = connected && stamp is num && stamp.isFinite && (DateTime.now().millisecondsSinceEpoch / 1000 - stamp).abs() <= 90;
    final charge = current['battery_ac_charge_w'], discharge = current['battery_ac_discharge_w'];
    final validPower = charge is num && charge.isFinite && discharge is num && discharge.isFinite;
    final net = validPower ? (charge - discharge) : 0;
    final label = level == null ? 'Mesure indisponible' : !fresh ? 'Dernière mesure · état non actualisé' : !validPower ? 'État de charge indisponible' : net > 20 ? 'En charge · ${number(net, 'W')}' : net < -20 ? 'En décharge · ${number(-net, 'W')}' : level >= 100 ? 'Pleine · au repos' : 'Au repos';
    final color = fresh && validPower && net < -20 ? dischargeRed : green;
    return Card(child: Padding(padding: const EdgeInsets.all(16), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Expanded(child: Container(height: 78, decoration: BoxDecoration(border: Border.all(color: Colors.blueGrey.shade200, width: 3), borderRadius: BorderRadius.circular(13)), child: ClipRRect(borderRadius: BorderRadius.circular(9), child: Stack(children: [
          if (level != null) FractionallySizedBox(widthFactor: level / 100, child: Container(color: color.withValues(alpha: .65))),
          Center(child: Text(number(level, '%'), style: const TextStyle(fontSize: 26, fontWeight: FontWeight.bold))),
        ])))),
        Container(width: 8, height: 27, decoration: BoxDecoration(color: Colors.blueGrey.shade200, borderRadius: const BorderRadius.horizontal(right: Radius.circular(5)))),
      ]),
      const SizedBox(height: 12),
      Text(label, style: TextStyle(fontWeight: FontWeight.bold, color: fresh ? color : Colors.blueGrey[200])),
      const SizedBox(height: 4),
      Text(level == null ? 'Niveau de batterie indisponible' : 'Niveau mesuré : ${number(level, '%')} · ≈ ${number(level * 5.76 / 100, 'kWh', decimals: 2)} / 5,76 kWh', style: const TextStyle(fontWeight: FontWeight.w600)),
      Text('Charge et décharge enregistrées séparément', style: TextStyle(color: Colors.blueGrey[200], fontSize: 12)),
    ])));
  }
}

class SolarPanelTile extends StatelessWidget {
  const SolarPanelTile({super.key,required this.reading});
  final SolarPanelReading reading;
  @override Widget build(BuildContext context) {
    final available=reading.power != null;
    final details=reading.estimated?'Répartition estimée':!available?'Mesure en attente':reading.voltage != null && reading.current != null?'${reading.voltage!.toStringAsFixed(1).replaceAll('.', ',')} V · ${reading.current!.toStringAsFixed(2).replaceAll('.', ',')} A':'Mesure reçue';
    return Container(key:ValueKey('panneau-${reading.group}-${reading.number}'),decoration:BoxDecoration(borderRadius:BorderRadius.circular(13),border:Border.all(color:available?blue:const Color(0xff2a3c51)),gradient:LinearGradient(begin:Alignment.topLeft,end:Alignment.bottomRight,colors:available?[const Color(0xff245bac),const Color(0xff0d3476)]:[const Color(0xff213248),const Color(0xff152437)])),child:ClipRRect(borderRadius:BorderRadius.circular(12),child:CustomPaint(painter:_PanelGridPainter(),child:Padding(padding:const EdgeInsets.all(12),child:Column(crossAxisAlignment:CrossAxisAlignment.start,children:[Text('Panneau ${reading.number}',style:const TextStyle(fontWeight:FontWeight.w600)),const Spacer(),Text(number(reading.power,'W'),style:const TextStyle(fontSize:23,fontWeight:FontWeight.bold)),const SizedBox(height:4),Text(details,maxLines:2,overflow:TextOverflow.ellipsis,style:const TextStyle(fontSize:11,color:Color(0xffd8e9ff)))])))));
  }
}
class _PanelGridPainter extends CustomPainter {
  @override void paint(Canvas canvas,Size size){final paint=Paint()..color=Colors.white.withValues(alpha:.12)..strokeWidth=1;for(var i=1;i<4;i++){canvas.drawLine(Offset(size.width*i/4,0),Offset(size.width*i/4,size.height),paint);canvas.drawLine(Offset(0,size.height*i/4),Offset(size.width,size.height*i/4),paint);}}
  @override bool shouldRepaint(covariant _PanelGridPainter oldDelegate)=>false;
}

Json demoStatus()=>{'raspberry_temperature_c':42.1,'current':{'timestamp':DateTime.now().toIso8601String(),'production_w':1050,'consumption_w':420,'import_w':0,'export_w':30,'battery_enabled':true,'battery_soc_pct':63,'battery_timestamp':DateTime.now().millisecondsSinceEpoch/1000,'battery_ac_charge_w':600,'battery_ac_discharge_w':0,'pv2_w':200,'dtu_state':'online','linky_state':'online','shelly_state':'online','tp_link_state':'online','tongou_state':'online','surplus_simulation':{'dtu':{'state':'online','timestamp':DateTime.now().millisecondsSinceEpoch/1000,'panels':[for(var i=1;i<=4;i++){'port':i,'power_w':200+i*10}]}},'hoymiles_proxy':{'state':'online','timestamp':DateTime.now().millisecondsSinceEpoch/1000,'panels':[{'port':1,'power_w':95},{'port':2,'power_w':105}]}},'history':List.generate(24,(i)=>{'timestamp':DateTime.now().subtract(Duration(minutes:(23-i)*15)).toIso8601String(),'production_w':i*45,'consumption_w':300+i*5,'import_w':i<6?100:0,'export_w':i>18?25:0,'battery_charge_w':i>6?200:0,'battery_discharge_w':i<=6?80:0})};
Json demoReport()=>{'from_time':DateTime(DateTime.now().year,DateTime.now().month,1).toIso8601String(),'to_time':DateTime.now().toIso8601String(),'production_kwh':8.2,'production_complete':true,'consumption_kwh':6.1,'export_kwh':1.2,'battery_charge_kwh':2.3,'battery_discharge_kwh':1.1,'energy_cost':0.98,'total_cost':1.48,'subscription':0.5,'local_energy_kwh':4.9,'billing':{'hp_kwh':2.1,'hc_kwh':1.0,'import_kwh':3.1},'tariffs':{'hp_eur_kwh':0.25,'hc_eur_kwh':0.20,'abonnement_journalier_eur':0.5},'annual_real_readings':{'start':'2026-01-01','hp_kwh':350,'hc_kwh':120,'production_kwh':780,'export_kwh':120,'battery_charge_kwh':200,'battery_discharge_kwh':170,'edf_comparison':{'through':'2026-03-15','reference_year':2025,'cost_reduction_eur':25,'energy_reduction_kwh':100,'estimated_periods':['2025-01']},'reference_2025':{'hp_kwh':1200,'hc_kwh':400,'hp_eur_kwh':0.25,'hc_eur_kwh':0.20,'subscription_start':'2025-01-01','end':'2025-12-31','subscription_monthly_eur':12}}};
Json demoBattery()=>{'days':[{'date':DateTime.now().toIso8601String().substring(0,10),'ongoing':true,'display':['Exemple','—','—','19:30','19:32','3 h 20','—']}]};
Json demoSettings()=>{for(final key in ['tp_link','tongou_relay','linky','shelly','shelly2','battery']) key:{'enabled':true},'wireless_interfaces':[{'interface':'wlan2','name':'Alfa · Wi-Fi cabanon','connected':true}],'esp_devices':[{'id':'proxy','name':'ESP32 · proxy Bluetooth','enabled':true,'connected':true,'checked_at':DateTime.now().millisecondsSinceEpoch/1000},{'id':'router','name':'ESP32 · routeur cabanon','enabled':true,'connected':true,'checked_at':DateTime.now().millisecondsSinceEpoch/1000}]};
