import { useCallback, useEffect, useState } from 'react';
import { toast } from 'sonner';
import {
  AlertTriangle, CheckCircle2, Gauge, PackageX, RefreshCw,
  TrendingDown, Users, WalletCards,
} from 'lucide-react';
import apiClient from '../lib/apiClient';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { LoadingState } from '../components/LoadingState';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';

export default function DailyOperationsPanel() {
  const { language } = useLanguage();
  const ar = language === 'ar';
  const [dashboard, setDashboard] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const number = (value, digits = 2) => Number(value ?? 0).toLocaleString(ar ? 'ar-DZ' : 'fr-FR', { maximumFractionDigits: digits });
  const nullable = (value, suffix = '', digits = 2) => value == null ? '—' : `${number(value, digits)}${suffix}`;

  const load = useCallback(async (initial = false) => {
    if (initial) setLoading(true); else setRefreshing(true);
    try {
      const response = await apiClient.get('/cost-control/daily-dashboard');
      setDashboard(response.data);
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => { load(true); }, [load]);

  if (loading) return <LoadingState minHeight="40vh" />;
  if (!dashboard) return null;
  const food = dashboard.food_cost;
  return (
    <div className="space-y-6" data-testid="daily-operations-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xl font-bold">{ar ? 'لوحة المتابعة اليومية' : 'Tableau de bord quotidien'} · {dashboard.date}</h2>
          <p className="text-sm text-muted-foreground">{ar ? 'قراءة فقط: لا تنشئ لقطات جرد أو تقارير أو حركات مالية.' : 'Lecture seule : aucun snapshot, rapport ou mouvement créé.'}</p>
        </div>
        <Button onClick={() => load(false)} disabled={refreshing} variant="outline" className="gap-2" data-testid="refresh-daily-dashboard"><RefreshCw className={`h-4 w-4 ${refreshing ? 'animate-spin' : ''}`} />{ar ? 'تحديث القراءة' : 'Actualiser'}</Button>
      </div>

      {dashboard.data_flags?.length > 0 && <div className="flex gap-3 rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900" data-testid="daily-dashboard-flags"><AlertTriangle className="h-5 w-5 shrink-0" /><div><p className="font-medium">{ar ? 'بعض المؤشرات تحتاج مصدرًا مكتملًا' : 'Certains indicateurs demandent une source complète'}</p><p className="mt-1 font-mono text-xs">{dashboard.data_flags.join(' · ')}</p></div></div>}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'صافي مبيعات اليوم' : 'Ventes nettes du jour'}</p><p className="mt-2 text-2xl font-bold" data-testid="daily-net-sales">{number(dashboard.net_sales)}</p><p className="text-xs text-muted-foreground">{ar ? 'دج — مبيعات ومرتجعات موقعة' : 'DZD — événements signés'}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'هامش المساهمة' : 'Marge sur coût variable'}</p><p className={`mt-2 text-2xl font-bold ${dashboard.contribution_margin < 0 ? 'text-red-700' : ''}`} data-testid="daily-contribution-margin">{number(dashboard.contribution_margin)}</p><p className="text-xs text-muted-foreground">{nullable(dashboard.contribution_margin_pct, '%')}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Food Cost</p><p className="mt-2 text-2xl font-bold" data-testid="daily-food-cost">{nullable(food.percentage, '%')}</p><p className="text-xs text-muted-foreground">{food.actual_cost == null ? (ar ? 'يتطلب تقرير جرد يوميًا مكتملًا' : 'Rapport d’inventaire quotidien requis') : `${number(food.actual_cost)} ${ar ? 'دج' : 'DZD'} · ${ar ? 'الهدف' : 'Cible'} ${number(food.target_pct)}%`}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'نسبة العمالة' : 'Part main-d’œuvre'}</p><p className="mt-2 text-2xl font-bold" data-testid="daily-labor-percentage">{nullable(dashboard.labor.percentage, '%')}</p><p className="text-xs text-muted-foreground">{number(dashboard.labor.accrued_cost)} {ar ? 'دج مستحقة' : 'DZD courus'}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'هالك اليوم' : 'Pertes du jour'}</p><p className={`mt-2 text-2xl font-bold ${dashboard.waste.target_exceeded ? 'text-red-700' : ''}`} data-testid="daily-waste-value">{number(dashboard.waste.value)}</p><p className="text-xs text-muted-foreground">{nullable(dashboard.waste.percentage, '%')} · {dashboard.waste.entry_count} {ar ? 'سجل' : 'entrées'}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'أسعار شراء صفرية' : 'Prix d’achat nuls'}</p><p className="mt-2 text-2xl font-bold text-red-700" data-testid="daily-zero-price-count">{dashboard.zero_purchase_prices.count}</p><p className="text-xs text-muted-foreground">{ar ? 'مكوّنات تحتاج مراجعة' : 'Composants à vérifier'}</p></CardContent></Card>
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Gauge className="h-5 w-5" />{ar ? 'أكبر خمس فجوات — لقطة التقرير اليومي' : 'Top 5 écarts — rapport quotidien'}</CardTitle></CardHeader>
          <CardContent className="p-0"><div className="overflow-x-auto"><table className="w-full min-w-[760px] text-sm"><thead className="bg-muted/50 text-xs"><tr>{[ar ? 'المكوّن' : 'Composant', ar ? 'فعلي' : 'Réel', ar ? 'نظري' : 'Théorique', ar ? 'الفجوة' : 'Écart', '%', ar ? 'هالك مفسر' : 'Perte expliquée', ar ? 'غير مفسر' : 'Non expliqué'].map(label => <th key={label} className="p-3 text-start">{label}</th>)}</tr></thead><tbody>{dashboard.top_gaps.map(row => <tr key={row.product_id} className="border-t" data-testid={`daily-gap-${row.product_id}`}><td className="p-3 font-medium">{ar ? row.product_name : (row.name || row.product_name)}</td><td className="p-3 font-mono">{nullable(row.actual_qty, '', 4)}</td><td className="p-3 font-mono">{nullable(row.theoretical_qty, '', 4)}</td><td className="p-3 font-mono font-semibold">{nullable(row.gap_qty, '', 4)}</td><td className="p-3">{nullable(row.gap_pct, '%')}</td><td className="p-3 font-mono">{nullable(row.waste_qty, '', 4)}</td><td className="p-3 font-mono">{nullable(row.unexplained_gap_qty, '', 4)}</td></tr>)}</tbody></table>{!dashboard.top_gaps.length && <p className="p-10 text-center text-muted-foreground">{ar ? 'لا فجوات متاحة؛ أنشئ تقرير الاستهلاك اليومي بعد الجرد.' : 'Aucun écart disponible ; générez le rapport quotidien après inventaire.'}</p>}</div></CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><PackageX className="h-5 w-5" />{ar ? 'مخزون منخفض حسب الاستهلاك الفعلي' : 'Stock bas selon consommation réelle'}</CardTitle></CardHeader>
          <CardContent className="p-0"><div className="max-h-[480px] overflow-auto"><table className="w-full min-w-[700px] text-sm"><thead className="bg-muted/50 text-xs"><tr>{[ar ? 'المكوّن' : 'Composant', ar ? 'الرصيد' : 'Stock', ar ? 'الاستهلاك/يوم' : 'Usage/jour', ar ? 'أيام متبقية' : 'Jours restants', ar ? 'في مسودات' : 'Brouillons', ar ? 'التغطية معها' : 'Couverture avec'].map(label => <th key={label} className="p-3 text-start">{label}</th>)}</tr></thead><tbody>{dashboard.low_stock.map(row => <tr key={row.product_id} className="border-t" data-testid={`daily-low-stock-${row.product_id}`}><td className="p-3"><p className="font-medium">{ar ? row.name_ar : row.name}</p><Badge variant={row.status === 'out_of_stock' ? 'destructive' : 'outline'}>{row.status === 'out_of_stock' ? (ar ? 'نافد' : 'Rupture') : (ar ? 'منخفض' : 'Bas')}</Badge></td><td className="p-3 font-mono">{number(row.current_stock_qty, 4)} {row.unit_of_measure}</td><td className="p-3 font-mono">{number(row.daily_usage_qty, 4)}</td><td className="p-3 font-mono">{number(row.days_remaining)}</td><td className="p-3 font-mono">{number(row.on_order_qty, 4)}</td><td className="p-3 font-mono">{number(row.coverage_with_drafts_days)}</td></tr>)}</tbody></table>{!dashboard.low_stock.length && <p className="p-10 text-center text-muted-foreground">{ar ? 'لا عناصر تحت الحد، أو لا يوجد أساس استهلاك بعد.' : 'Aucun article sous le seuil ou base d’usage absente.'}</p>}</div></CardContent>
        </Card>
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><TrendingDown className="h-5 w-5" />{ar ? 'أطباق بهامش مساهمة سالب اليوم' : 'Plats à marge négative aujourd’hui'}</CardTitle></CardHeader>
          <CardContent className="space-y-2">{dashboard.negative_margin_dishes.map(row => <div key={row.product_id} className="flex items-center justify-between rounded-lg border border-red-100 bg-red-50/50 p-3" data-testid={`daily-negative-dish-${row.product_id}`}><div><p className="font-medium">{ar ? row.name_ar : row.name}</p><p className="text-xs text-muted-foreground">{ar ? 'إيراد' : 'Revenu'} {number(row.net_revenue)} · {ar ? 'تكلفة' : 'Coût'} {number(row.variable_cost)}</p></div><p className="font-mono font-bold text-red-700">{number(row.contribution_margin)}</p></div>)}{!dashboard.negative_margin_dishes.length && <p className="flex items-center gap-2 p-4 text-emerald-700"><CheckCircle2 className="h-5 w-5" />{ar ? 'لا أطباق سالبة الهامش في مبيعات اليوم.' : 'Aucun plat à marge négative aujourd’hui.'}</p>}</CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Users className="h-5 w-5" />{ar ? 'جودة التكاليف وزيادات الموردين' : 'Qualité des coûts et hausses fournisseurs'}</CardTitle></CardHeader>
          <CardContent className="space-y-2">
            {dashboard.zero_purchase_prices.items.slice(0, 8).map(item => <div key={`zero-${item.product_id}`} className="flex justify-between rounded-lg border p-3 text-sm"><span>{item.product_name}</span><Badge variant="destructive">{ar ? 'سعر صفري' : 'Prix nul'}</Badge></div>)}
            {dashboard.price_increase_alerts.slice(0, 8).map((alert, index) => <div key={`${alert.product_id}-${alert.reference}-${index}`} className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm"><p className="font-medium">{alert.product_name} · +{number(alert.change_percent)}%</p><p className="text-xs text-muted-foreground">{number(alert.old_price)} ← {number(alert.new_price)} · {alert.supplier_name || alert.reference}</p></div>)}
            {!dashboard.zero_purchase_prices.items.length && !dashboard.price_increase_alerts.length && <p className="flex items-center gap-2 p-4 text-emerald-700"><CheckCircle2 className="h-5 w-5" />{ar ? 'لا مشكلات أسعار ظاهرة.' : 'Aucun problème de prix visible.'}</p>}
          </CardContent>
        </Card>
      </div>

      <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-4 text-xs text-muted-foreground" data-testid="daily-dashboard-sources"><WalletCards className="h-4 w-4" /><span>{ar ? 'تقرير اليوم' : 'Rapport du jour'}: {dashboard.source_refs.daily_usage_report_id || '—'}</span><span>SHA-256 {dashboard.source_refs.daily_usage_report_hash?.slice(0, 12) || '—'}</span><span>{ar ? 'مراجع البيع' : 'Références ventes'}: {dashboard.source_refs.profitability_sale_refs.length}</span><span>{ar ? 'وقت القراءة' : 'Lecture'}: {new Date(dashboard.generated_at).toLocaleString(ar ? 'ar-DZ' : 'fr-FR')}</span></div>
    </div>
  );
}
