// ignore: deprecated_member_use
import 'package:flutter/material.dart';

enum EnergySeries { production, house, imported, exported, charge, discharge }

const seriesLabels = <EnergySeries, String>{EnergySeries.production:'Production', EnergySeries.house:'Maison', EnergySeries.imported:'Achat EDF', EnergySeries.exported:'Injection EDF', EnergySeries.charge:'Charge batterie', EnergySeries.discharge:'Décharge batterie'};
const seriesColors = <EnergySeries, Color>{EnergySeries.production:Color(0xff94baff), EnergySeries.house:Colors.white, EnergySeries.imported:Color(0xffb79aff), EnergySeries.exported:Color(0xffffd27a), EnergySeries.charge:Color(0xff4ee2a4), EnergySeries.discharge:Color(0xffff8797)};

double? energyValue(dynamic sample, EnergySeries series) {
  if (sample is! Map) return null;
  double? val(String key) { final v = sample[key]; return v is num && v.isFinite ? v.toDouble() : null; }
  switch (series) {
    case EnergySeries.production: return val('display_production_w') ?? val('production_w');
    case EnergySeries.house: return val('display_consumption_w') ?? val('consumption_w');
    case EnergySeries.imported: return val('import_w');
    case EnergySeries.exported: return val('export_w');
    case EnergySeries.charge:
    case EnergySeries.discharge:
      final charge = val('battery_charge_w'), discharge = val('battery_discharge_w');
      if (charge == null || discharge == null) return null;
      final net = charge - discharge;
      if (series == EnergySeries.charge) return net >= 0 ? net : null;
      return net <= 0 ? net : null;
  }
}

String? historyTime(dynamic row) {
  if (row is! Map) return null;
  final date = DateTime.tryParse('${row['timestamp'] ?? ''}');
  if (date == null) return null;
  final local = date.toLocal();
  return '${local.hour.toString().padLeft(2,'0')}:${local.minute.toString().padLeft(2,'0')}';
}

class EnergyChart extends StatefulWidget {
  const EnergyChart({super.key, required this.history, this.period = 'today', this.onPeriodChanged, this.loading = false, this.periodError});
  final List history;
  final String period;
  final ValueChanged<String>? onPeriodChanged;
  final bool loading;
  final String? periodError;
  @override State<EnergyChart> createState() => _EnergyChartState();
}

class _EnergyChartState extends State<EnergyChart> {
  EnergySeries? selected;
  int? cursor;
  @override void didUpdateWidget(covariant EnergyChart oldWidget) { super.didUpdateWidget(oldWidget); if (cursor != null && cursor! >= widget.history.length) cursor = null; }
  @override Widget build(BuildContext context) {
    final history = widget.history, visible = selected == null ? EnergySeries.values : [selected!];
    final sample = cursor != null && cursor! < history.length ? history[cursor!] : null;
    return Column(crossAxisAlignment:CrossAxisAlignment.start, children:[
      Wrap(spacing:6, crossAxisAlignment:WrapCrossAlignment.center, children:[
        const Text('Période', style:TextStyle(fontSize:12)),
        ChoiceChip(label:const Text('Aujourd’hui'), selected:widget.period == 'today', onSelected:(_)=>widget.onPeriodChanged?.call('today')),
        ChoiceChip(label:const Text('Hier'), selected:widget.period == 'yesterday', onSelected:(_)=>widget.onPeriodChanged?.call('yesterday')),
        if(widget.loading) const SizedBox(width:16,height:16,child:CircularProgressIndicator(strokeWidth:2)),
      ]),
      if(widget.periodError != null) Padding(padding:const EdgeInsets.only(top:6),child:Text(widget.periodError!,style:const TextStyle(fontSize:12,color:Color(0xffffd27a)))),
      const SizedBox(height:8),
      Text('Touchez une légende pour isoler une courbe ; touchez le graphique pour lire les valeurs.', style:TextStyle(color:Colors.blueGrey[200],fontSize:12)),
      const SizedBox(height:8),
      Wrap(spacing:6,runSpacing:3,children:[for(final series in EnergySeries.values) FilterChip(label:Text(seriesLabels[series]!),selected:selected==series,showCheckmark:false,labelStyle:TextStyle(color:seriesColors[series],fontSize:12),onSelected:(_)=>setState((){selected=selected==series?null:series;cursor=null;})), if(selected!=null) TextButton(onPressed:()=>setState((){selected=null;cursor=null;}),child:const Text('Toutes les courbes'))]),
      if(history.length < 2) const Padding(padding:EdgeInsets.symmetric(vertical:24),child:Text('Pas assez de mesures pour tracer les courbes.')) else LayoutBuilder(builder:(context,constraints){
        void position(double x) { final width=constraints.maxWidth; if(width<=0)return; setState(()=>cursor=((x/width).clamp(0.0,1.0)*(history.length-1)).round()); }
        final chartWidth = constraints.maxWidth;
        final tooltipWidth = chartWidth < 210 ? chartWidth : 210.0;
        final cursorX = cursor == null ? 0.0 : cursor! * chartWidth / (history.length - 1);
        final tooltipLeft = (cursorX + tooltipWidth + 12 <= chartWidth ? cursorX + 8 : cursorX - tooltipWidth - 8).clamp(0.0, (chartWidth - tooltipWidth).clamp(0.0, double.infinity));
        return Column(children:[MouseRegion(onHover:(event)=>position(event.localPosition.dx),child:GestureDetector(behavior:HitTestBehavior.opaque,onTapDown:(d)=>position(d.localPosition.dx),onHorizontalDragUpdate:(d)=>position(d.localPosition.dx),child:SizedBox(key:const ValueKey('energy-plot'),height:180,width:double.infinity,child:Stack(children:[
          Positioned.fill(child:CustomPaint(painter:_EnergyPainter(history,visible,cursor))),
          if(sample != null) Positioned(left:tooltipLeft,top:4,width:tooltipWidth,child:IgnorePointer(child:Container(key:const ValueKey('energy-tooltip'),padding:const EdgeInsets.symmetric(horizontal:8,vertical:5),decoration:BoxDecoration(color:const Color(0xf2091524),border:Border.all(color:const Color(0xff668099)),borderRadius:BorderRadius.circular(7)),child:Column(crossAxisAlignment:CrossAxisAlignment.start,mainAxisSize:MainAxisSize.min,children:[
            Text(historyTime(sample) ?? 'Heure inconnue',style:const TextStyle(fontSize:11,fontWeight:FontWeight.bold)),
            if(sample is Map && sample['production_partial'] == true) const Text('Production partielle',style:TextStyle(fontSize:11,color:Color(0xffffd27a))),
            if(sample is Map && sample['consumption_partial'] == true) const Text('Maison : estimation partielle',style:TextStyle(fontSize:11,color:Color(0xffffd27a))),
            for(final series in visible) if(energyValue(sample,series)!=null) Text('${seriesLabels[series]} : ${energyValue(sample,series)!.abs().round()} W',maxLines:1,overflow:TextOverflow.ellipsis,style:TextStyle(fontSize:11,color:seriesColors[series])),
            if(!visible.any((series)=>energyValue(sample,series)!=null)) const Text('Mesures indisponibles',style:TextStyle(fontSize:11)),
          ])))),
        ])))),
          Row(mainAxisAlignment:MainAxisAlignment.spaceBetween,children:[Text(historyTime(history.first)??'—',style:const TextStyle(fontSize:11)),const Text('Puissance (W)',style:TextStyle(fontSize:11)),Text(historyTime(history.last)??'—',style:const TextStyle(fontSize:11))])]);
      }),
    ]);
  }
}

class _EnergyPainter extends CustomPainter {
  _EnergyPainter(this.history,this.visible,this.cursor);
  final List history;
  final List<EnergySeries> visible;
  final int? cursor;
  @override void paint(Canvas canvas, Size size) {
    if(history.length<2)return;
    final values=[for(final s in visible) for(final p in history) if(energyValue(p,s)!=null) energyValue(p,s)!];
    var upper=100.0, lower=0.0;
    for(final value in values){ if(value>upper)upper=value; if(value<lower)lower=value; }
    upper*=1.1; if(lower<0)lower*=1.1;
    double y(double value)=>size.height-8-(value-lower)/(upper-lower)*(size.height-16);
    final grid=Paint()..color=const Color(0xff35506c)..strokeWidth=1;
    canvas.drawLine(Offset(0,y(0)),Offset(size.width,y(0)),grid);
    for(final series in visible){
      final path=Path(); var started=false;
      for(var i=0;i<history.length;i++){
        final value=energyValue(history[i],series);
        if(value==null){started=false;continue;}
        final x=i*size.width/(history.length-1);
        if(started){path.lineTo(x,y(value));}else{path.moveTo(x,y(value));started=true;}
      }
      canvas.drawPath(path,Paint()..color=seriesColors[series]!..strokeWidth=2..style=PaintingStyle.stroke..strokeCap=StrokeCap.round);
    }
    if(cursor != null && cursor! < history.length){final x=cursor!*size.width/(history.length-1); canvas.drawLine(Offset(x,0),Offset(x,size.height),Paint()..color=Colors.white54..strokeWidth=1);}
  }
  @override bool shouldRepaint(covariant _EnergyPainter oldDelegate)=>oldDelegate.history!=history||oldDelegate.visible!=visible||oldDelegate.cursor!=cursor;
}
