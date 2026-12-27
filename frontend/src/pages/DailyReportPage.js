import { useState, useEffect, useCallback } from 'react';
import apiClient from '../lib/apiClient';
import { localDateKey, periodBounds } from '../lib/periodRanges';
import { Layout } from '../components/Layout';
import { useLanguage } from '../contexts/LanguageContext';
import { useDateFormat } from '../contexts/DateFormatContext';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Link } from 'react-router-dom';
import {
  ShoppingCart, Banknote, TrendingUp, TrendingDown, Package,
  Receipt, AlertTriangle, Calendar, RefreshCw, Equal, ArrowRight, ArrowLeft,
  CreditCard, Wallet, Globe, Smartphone, Tv, Wrench,
} from 'lucide-react';

export default function DailyReportPage() {
  const { language, isRTL: _isRTL } = useLanguage();
  const { formatCurrency } = useDateFormat();
  const ar = language === 'ar';

  const [loading, setLoading] = useState(true);
  const [salesStats, setSalesStats] = useState({ today: { total: 0, count: 0 }, month: { total: 0, count: 0 } });
  const [profitStats, setProfitStats] = useState({ monthly_revenue: 0, monthly_expenses: 0, monthly_profit: 0 });
  const [cashBoxes, setCashBoxes] = useState([]);
  const [stats, setStats] = useState({ low_stock_count: 0, total_products: 0, total_customers: 0 });
  const [todayExpenses, setTodayExpenses] = useState(0);
  const [todaySales, setTodaySales] = useState([]);
  const [periodSales, setPeriodSales] = useState([]);
  const [dailyFull, setDailyFull] = useState(null);
  const [rangePreset, setRangePreset] = useState('today');
  const [fromDate, setFromDate] = useState(() => localDateKey());
  const [toDate, setToDate] = useState(() => localDateKey());
  const [appliedFrom, setAppliedFrom] = useState(() => localDateKey());
  const [appliedTo, setAppliedTo] = useState(() => localDateKey());
  const [lastUpdated, setLastUpdated] = useState(null);

  const fetchAll = useCallback(async () => {
    setLoading(true);
    try {
      const b = periodBounds(rangePreset, appliedFrom, appliedTo);
      const todayKey = localDateKey();
      const rangeUrl = `/reports/period?start_date=${b.fromKey}&end_date=${b.toKey}`;
      const todayUrl = `/reports/period?start_date=${todayKey}&end_date=${todayKey}`;
      const [todayReportRes, rangeReportRes, salesStatsRes, profitRes, cashRes, statsRes, fullRes] = await Promise.all([
        apiClient.get(todayUrl),
        apiClient.get(rangeUrl),
        apiClient.get('/dashboard/sales-stats'),
        apiClient.get('/dashboard/profit-stats'),
        apiClient.get('/cash-boxes'),
        apiClient.get('/stats'),
        apiClient.get('/reports/daily-full'),
      ]);
      const todayData = todayReportRes.data || {};
      const rangeData = rangeReportRes.data || {};
      setTodaySales(todayData.sales || []);
      setPeriodSales(rangeData.sales || []);
      setTodayExpenses(Number(todayData.expenses_total) || 0);
      setSalesStats(salesStatsRes.data || { today: { total: 0, count: 0 }, month: { total: 0, count: 0 } });
      setDailyFull(fullRes.data || null);
      setProfitStats(profitRes.data || { monthly_profit: 0 });
      setCashBoxes(cashRes.data || []);
      setStats(statsRes.data || {});
      setLastUpdated(new Date());
    } catch (e) {
      console.error('Daily report load failed', e);
    } finally {
      setLoading(false);
    }
  }, [rangePreset, appliedFrom, appliedTo]);

  useEffect(() => { fetchAll(); }, [fetchAll]);

  const today = new Date();
  const todayStr = today.toLocaleDateString(ar ? 'ar-DZ' : 'fr-FR', {
    weekday: 'long', year: 'numeric', month: 'long', day: 'numeric',
  });

  const totalCash = cashBoxes.reduce((sum, b) => sum + (b.balance || 0), 0);
  const todayRevenue = todaySales.reduce((sum, x) => sum + (Number(x.total) || 0), 0);
  const periodLabel = (() => { try { const b = periodBounds(rangePreset, appliedFrom, appliedTo); return `${b.fromKey} — ${b.toKey}`; } catch (_e) { return ''; } })();
  const todayProfit = todayRevenue - todayExpenses;
  const monthProfit = profitStats.monthly_profit || 0;

  if (loading) {
    return (
      <Layout>
        <div className="flex items-center justify-center min-h-[60vh]">
          <div className="spinner" />
        </div>
      </Layout>
    );
  }

  const Arrow = () => ar ? <ArrowLeft className="h-4 w-4" /> : <ArrowRight className="h-4 w-4" />;

  return (
    <Layout>
      <div className="space-y-6 animate-fade-in" dir={ar ? 'rtl' : 'ltr'}>

        {/* Header */}
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h1 className="text-3xl font-bold tracking-tight flex items-center gap-3">
              <div className="p-2 rounded-xl bg-primary/10">
                <Calendar className="h-7 w-7 text-primary" />
              </div>
              {ar ? 'التقرير اليومي' : 'Rapport Journalier'}
            </h1>
            <p className="text-muted-foreground mt-1 text-sm">{todayStr}</p>
          </div>
          <Button variant="outline" size="sm" onClick={fetchAll} className="gap-2 self-start sm:self-auto">
            <RefreshCw className="h-4 w-4" />
            {lastUpdated && (
              <span className="text-xs text-muted-foreground">
                {lastUpdated.toLocaleTimeString(ar ? 'ar-DZ' : 'fr-FR', { timeStyle: 'short' })}
              </span>
            )}
          </Button>
        </div>

        <div className="rounded-xl border bg-card p-3 space-y-3" data-testid="daily-report-period-controls">
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
            {[['today', 'اليوم'], ['yesterday', 'الأمس'], ['week', 'الأسبوع'], ['month', 'هذا الشهر'], ['custom', 'تخصيص التاريخ']].map(([key, label]) => (
              <Button key={key} size="sm" variant={rangePreset === key ? 'default' : 'outline'} className="font-bold"
                data-testid={`daily-range-${key}`}
                onClick={() => setRangePreset(key)}>{label}</Button>
            ))}
          </div>
          {rangePreset === 'custom' && (
            <div className="flex items-end gap-3 flex-wrap" data-testid="daily-custom-dates">
              <label className="text-xs font-bold">{ar ? 'من' : 'Du'}<Input type="date" value={fromDate} onChange={e => setFromDate(e.target.value)} className="mt-1 w-40" dir="ltr" data-testid="daily-from" /></label>
              <label className="text-xs font-bold">{ar ? 'إلى' : 'Au'}<Input type="date" value={toDate} onChange={e => setToDate(e.target.value)} className="mt-1 w-40" dir="ltr" data-testid="daily-to" /></label>
              <Button size="sm" disabled={!fromDate || !toDate} onClick={() => { setAppliedFrom(fromDate); setAppliedTo(toDate); }} data-testid="daily-custom-apply">{ar ? 'عرض' : 'Afficher'}</Button>
            </div>
          )}
          <p className="text-xs text-muted-foreground font-semibold">{ar ? 'فترة قائمة الطلبات أدناه: ' : 'Période des commandes : '}{periodLabel} — {ar ? 'البطاقات الأربع التالية خاصة باليوم فقط' : 'les 4 cartes restent celles du jour'}</p>
        </div>

        {/* ── Today's Sales KPIs ── */}
        <div>
          <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wide mb-3">
            {ar ? 'مبيعات اليوم' : "Ventes d'aujourd'hui"}
          </h2>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            {[
              {
                label: ar ? 'إجمالي المبيعات' : 'Total des ventes',
                value: `${formatCurrency(todayRevenue)} DA`,
                icon: ShoppingCart, color: 'emerald',
                sub: `${todaySales.length} ${ar ? 'عملية' : 'opérations'}`,
              },
              {
                label: ar ? 'المبلغ المحصّل' : 'Montant encaissé',
                value: `${formatCurrency(
                  todaySales.reduce((s, x) => s + (x.paid_amount || 0), 0)
                )} DA`,
                icon: Banknote, color: 'blue',
                sub: ar ? 'نقداً + بنك' : 'Cash + Virement',
              },
              {
                label: ar ? 'ديون اليوم' : "Créances du jour",
                value: `${formatCurrency(
                  todaySales.reduce((s, x) => s + (x.remaining || 0), 0)
                )} DA`,
                icon: CreditCard, color: 'amber',
                sub: `${todaySales.filter(x => x.remaining > 0).length} ${ar ? 'زبون' : 'clients'}`,
              },
              {
                label: ar ? 'مصاريف اليوم' : "Dépenses du jour",
                value: `${formatCurrency(todayExpenses)} DA`,
                icon: TrendingDown, color: 'red',
                sub: ar ? 'إجمالي المصاريف' : 'Total dépenses',
              },
            ].map(({ label, value, icon: Icon, color, sub }) => (
              <Card key={label} className="border-0 shadow-sm hover:shadow-md transition-shadow">
                <CardContent className="p-4">
                  <div className={`p-2 rounded-lg bg-${color}-100 dark:bg-${color}-950/30 w-fit mb-2`}>
                    <Icon className={`h-4 w-4 text-${color}-600`} />
                  </div>
                  <p className="text-xs text-muted-foreground mb-0.5">{label}</p>
                  <p className={`text-xl font-bold text-${color}-600`}>{value}</p>
                  {sub && <p className="text-xs text-muted-foreground mt-0.5">{sub}</p>}
                </CardContent>
              </Card>
            ))}
          </div>
        </div>

        {/* ── p119: All business lines today ── */}
        {dailyFull && (
          <div data-testid="daily-full-report">
            <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wide mb-3">
              {ar ? 'كل الأنشطة اليوم' : "Toutes les activités du jour"}
            </h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
              {/* POS / inventory sales */}
              <Card className="border-0 shadow-sm" data-testid="dr-pos-card">
                <CardContent className="p-4 space-y-1.5">
                  <div className="flex items-center gap-2 mb-1">
                    <div className="p-2 rounded-lg bg-emerald-100 dark:bg-emerald-950/30 w-fit"><ShoppingCart className="h-4 w-4 text-emerald-600" /></div>
                    <span className="font-semibold text-sm">{ar ? 'مبيعات المخزون (POS)' : 'Ventes stock (POS)'}</span>
                  </div>
                  <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'المبيعات' : 'Ventes'}</span><span className="font-bold">{formatCurrency(dailyFull.pos?.total || 0)} DA</span></div>
                  <div className="flex justify-between text-xs"><span className="text-muted-foreground">{dailyFull.pos?.count || 0} {ar ? 'عملية' : 'op.'}</span><span className="text-emerald-600">{ar ? 'ربح' : 'profit'}: {formatCurrency(dailyFull.pos?.profit || 0)}</span></div>
                  <div className="flex justify-between text-xs"><span className="text-amber-600">{ar ? 'دين' : 'crédit'}: {formatCurrency(dailyFull.pos?.debt || 0)}</span><span className="text-muted-foreground">{ar ? 'مرتجع' : 'retours'}: {dailyFull.pos?.returned_count || 0}</span></div>
                </CardContent>
              </Card>
              {/* E-commerce */}
              <Card className="border-0 shadow-sm" data-testid="dr-ecom-card">
                <CardContent className="p-4 space-y-1.5">
                  <div className="flex items-center gap-2 mb-1">
                    <div className="p-2 rounded-lg bg-blue-100 dark:bg-blue-950/30 w-fit"><Globe className="h-4 w-4 text-blue-600" /></div>
                    <span className="font-semibold text-sm">{ar ? 'المتجر الإلكتروني' : 'Boutique en ligne'}</span>
                  </div>
                  <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'طلبات جديدة' : 'Nouvelles cmd'}</span><span className="font-bold">{dailyFull.ecom?.new_count || 0} ({formatCurrency(dailyFull.ecom?.new_total || 0)} DA)</span></div>
                  <div className="flex justify-between text-xs"><span className="text-emerald-600">{ar ? 'سُلّمت اليوم' : 'livrées'}: {dailyFull.ecom?.delivered_count || 0}</span><span className="text-emerald-600">{formatCurrency(dailyFull.ecom?.delivered_total || 0)} DA</span></div>
                  <div className="flex justify-between text-xs"><span className="text-blue-600">{ar ? 'قيد التوصيل' : 'en transit'}: {dailyFull.ecom?.in_transit_count || 0} ({formatCurrency(dailyFull.ecom?.in_transit_total || 0)})</span><span className="text-red-600">{ar ? 'ملغي/مرتجع' : 'annul./ret.'}: {(dailyFull.ecom?.cancelled_today || 0) + (dailyFull.ecom?.refunded_today || 0)}</span></div>
                </CardContent>
              </Card>
              {/* Recharge */}
              <Card className="border-0 shadow-sm" data-testid="dr-recharge-card">
                <CardContent className="p-4 space-y-1.5">
                  <div className="flex items-center gap-2 mb-1">
                    <div className="p-2 rounded-lg bg-teal-100 dark:bg-teal-950/30 w-fit"><Smartphone className="h-4 w-4 text-teal-600" /></div>
                    <span className="font-semibold text-sm">{ar ? 'شحن الرصيد' : 'Recharge'}</span>
                  </div>
                  <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'المبيعات' : 'Ventes'}</span><span className="font-bold">{formatCurrency(dailyFull.recharge?.amount || 0)} DA</span></div>
                  <div className="flex justify-between text-xs"><span className="text-muted-foreground">{dailyFull.recharge?.count || 0} {ar ? 'عملية' : 'op.'}</span><span className="text-emerald-600">{ar ? 'ربح' : 'profit'}: {formatCurrency(dailyFull.recharge?.profit || 0)}</span></div>
                </CardContent>
              </Card>
              {/* Digital / IPTV */}
              <Card className="border-0 shadow-sm" data-testid="dr-digital-card">
                <CardContent className="p-4 space-y-1.5">
                  <div className="flex items-center gap-2 mb-1">
                    <div className="p-2 rounded-lg bg-purple-100 dark:bg-purple-950/30 w-fit"><Tv className="h-4 w-4 text-purple-600" /></div>
                    <span className="font-semibold text-sm">{ar ? 'الخدمات الرقمية / IPTV' : 'Services digitaux / IPTV'}</span>
                  </div>
                  <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'المداخيل' : 'Revenus'}</span><span className="font-bold">{formatCurrency(dailyFull.digital?.revenue || 0)} DA</span></div>
                  <div className="flex justify-between text-xs"><span className="text-muted-foreground">{dailyFull.digital?.completed_count || 0} {ar ? 'مكتمل' : 'complétées'}</span><span className="text-amber-600">{dailyFull.digital?.pending_count || 0} {ar ? 'معلّق' : 'en attente'}</span></div>
                </CardContent>
              </Card>
              {/* Repairs */}
              <Card className="border-0 shadow-sm" data-testid="dr-repairs-card">
                <CardContent className="p-4 space-y-1.5">
                  <div className="flex items-center gap-2 mb-1">
                    <div className="p-2 rounded-lg bg-orange-100 dark:bg-orange-950/30 w-fit"><Wrench className="h-4 w-4 text-orange-600" /></div>
                    <span className="font-semibold text-sm">{ar ? 'الصيانة' : 'Réparations'}</span>
                  </div>
                  <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'مداخيل التسليم' : 'Revenus livrés'}</span><span className="font-bold">{formatCurrency(dailyFull.repairs?.revenue || 0)} DA</span></div>
                  <div className="flex justify-between text-xs"><span className="text-muted-foreground">{ar ? 'استلام اليوم' : 'reçus'}: {dailyFull.repairs?.received_today || 0} · {ar ? 'تسليم' : 'livrés'}: {dailyFull.repairs?.delivered_today || 0}</span><span className="text-blue-600">{ar ? 'قيد العمل' : 'en cours'}: {dailyFull.repairs?.in_progress || 0}</span></div>
                </CardContent>
              </Card>
              {/* Grand total */}
              <Card className="border-0 shadow-sm border-l-4 border-l-primary" data-testid="dr-total-card">
                <CardContent className="p-4 space-y-1.5">
                  <div className="flex items-center gap-2 mb-1">
                    <div className="p-2 rounded-lg bg-primary/10 w-fit"><Wallet className="h-4 w-4 text-primary" /></div>
                    <span className="font-semibold text-sm">{ar ? 'إجمالي دخل اليوم (كل الأنشطة)' : 'Revenu total du jour'}</span>
                  </div>
                  <p className="text-2xl font-bold text-primary">{formatCurrency(dailyFull.total_revenue || 0)} DA</p>
                  <div className="flex justify-between text-xs"><span className="text-muted-foreground">{ar ? 'رأس المال' : 'Capital'}: {formatCurrency(dailyFull.capital || 0)}</span><span className="text-red-600">{ar ? 'مصاريف' : 'dép.'}: {formatCurrency(dailyFull.expenses?.total || 0)}</span></div>
                </CardContent>
              </Card>
            </div>
          </div>
        )}

        {/* ── Profit ── */}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {/* Today profit */}
          <Card className={`border-0 shadow-sm border-l-4 ${todayProfit >= 0 ? 'border-l-emerald-500' : 'border-l-red-500'}`}>
            <CardContent className="p-4">
              <div className="flex items-center gap-2 mb-2">
                <Equal className={`h-4 w-4 ${todayProfit >= 0 ? 'text-emerald-600' : 'text-red-600'}`} />
                <span className="text-xs text-muted-foreground font-medium">
                  {ar ? 'صافي ربح اليوم' : "Bénéfice net d'aujourd'hui"}
                </span>
              </div>
              <p className={`text-2xl font-bold ${todayProfit >= 0 ? 'text-emerald-600' : 'text-red-600'}`}>
                {todayProfit >= 0 ? '+' : ''}{formatCurrency(todayProfit)} DA
              </p>
              <p className="text-xs text-muted-foreground mt-1">
                {ar ? 'مبيعات - مصاريف' : 'Ventes - Dépenses'}
              </p>
            </CardContent>
          </Card>

          {/* Month sales */}
          <Card className="border-0 shadow-sm">
            <CardContent className="p-4">
              <div className="flex items-center gap-2 mb-2">
                <TrendingUp className="h-4 w-4 text-blue-600" />
                <span className="text-xs text-muted-foreground font-medium">
                  {ar ? 'مبيعات الشهر' : 'Ventes du mois'}
                </span>
              </div>
              <p className="text-2xl font-bold text-blue-600">
                {formatCurrency(salesStats.month?.total || 0)} DA
              </p>
              <p className="text-xs text-muted-foreground mt-1">
                {salesStats.month?.count || 0} {ar ? 'عملية' : 'opérations'}
              </p>
            </CardContent>
          </Card>

          {/* Month profit */}
          <Card className={`border-0 shadow-sm border-l-4 ${monthProfit >= 0 ? 'border-l-purple-500' : 'border-l-red-500'}`}>
            <CardContent className="p-4">
              <div className="flex items-center gap-2 mb-2">
                <Wallet className="h-4 w-4 text-purple-600" />
                <span className="text-xs text-muted-foreground font-medium">
                  {ar ? 'ربح الشهر' : 'Bénéfice mensuel'}
                </span>
              </div>
              <p className={`text-2xl font-bold ${monthProfit >= 0 ? 'text-purple-600' : 'text-red-600'}`}>
                {monthProfit >= 0 ? '+' : ''}{formatCurrency(monthProfit)} DA
              </p>
              <p className="text-xs text-muted-foreground mt-1">
                {ar ? 'بعد المصاريف والمشتريات' : 'Après dépenses et achats'}
              </p>
            </CardContent>
          </Card>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">

          {/* ── Cash boxes ── */}
          <Card className="border-0 shadow-sm">
            <CardHeader className="pb-2">
              <CardTitle className="text-sm font-semibold flex items-center gap-2">
                <Banknote className="h-4 w-4 text-primary" />
                {ar ? 'الصناديق النقدية' : 'Caisses enregistreuses'}
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-2">
              {cashBoxes.length === 0 ? (
                <p className="text-sm text-muted-foreground">{ar ? 'لا توجد صناديق' : 'Aucune caisse'}</p>
              ) : (
                <>
                  {cashBoxes.map(box => (
                    <div key={box.id} className="flex items-center justify-between p-2.5 bg-muted/30 rounded-lg">
                      <span className="text-sm font-medium">{box.name}</span>
                      <span className={`font-bold text-sm ${(box.balance || 0) < 0 ? 'text-red-600' : 'text-emerald-600'}`}>
                        {formatCurrency(box.balance || 0)} DA
                      </span>
                    </div>
                  ))}
                  <div className="flex items-center justify-between pt-2 border-t font-semibold">
                    <span className="text-sm">{ar ? 'الإجمالي' : 'Total'}</span>
                    <span className="text-primary">{formatCurrency(totalCash)} DA</span>
                  </div>
                </>
              )}
              <Link to="/cash">
                <Button variant="ghost" size="sm" className="w-full mt-1 gap-1 text-muted-foreground">
                  {ar ? 'إدارة الصناديق' : 'Gérer les caisses'} <Arrow />
                </Button>
              </Link>
            </CardContent>
          </Card>

          {/* ── Today's Sales List ── */}
          <Card className="border-0 shadow-sm">
            <CardHeader className="pb-2">
              <CardTitle className="text-sm font-semibold flex items-center gap-2">
                <Receipt className="h-4 w-4 text-primary" />
                {ar ? 'مبيعات وطلبات الفترة المحددة' : 'Ventes et commandes de la période'}
                <Badge variant="secondary" className="ms-auto">{periodSales.length}</Badge>
              </CardTitle>
            </CardHeader>
            <CardContent>
              {periodSales.length === 0 ? (
                <div className="text-center py-6 text-muted-foreground text-sm">
                  <Receipt className="h-8 w-8 mx-auto mb-2 opacity-30" />
                  {ar ? 'لا توجد طلبات أو مبيعات في هذه الفترة' : 'Aucune vente sur cette période'}
                </div>
              ) : (
                <div className="space-y-1.5 max-h-72 overflow-y-auto">
                  {periodSales.map(sale => (
                    <div key={sale.id} className="flex items-center gap-2 p-2 rounded-lg hover:bg-muted/30 transition-colors text-sm">
                      <span className="font-mono text-xs text-muted-foreground">{sale.invoice_number}</span>
                      <span className="flex-1 truncate text-muted-foreground">
                        {sale.customer_name || (ar ? 'عابر' : 'Client')}
                      </span>
                      <span className="text-xs text-muted-foreground" dir="ltr">{new Date(sale.created_at).toLocaleDateString(ar ? 'ar-DZ' : 'fr-FR')}</span>
                      <span className="font-semibold text-primary">{sale.total?.toFixed(2)} DA</span>
                      {sale.remaining > 0.01 && (
                        <Badge className="bg-amber-100 text-amber-700 text-[10px] px-1">
                          {ar ? 'دين' : 'Crédit'}
                        </Badge>
                      )}
                    </div>
                  ))}
                </div>
              )}
              <Link to="/sales">
                <Button variant="ghost" size="sm" className="w-full mt-2 gap-1 text-muted-foreground">
                  {ar ? 'كل المبيعات' : 'Toutes les ventes'} <Arrow />
                </Button>
              </Link>
            </CardContent>
          </Card>

        </div>

        {/* ── Quick links ── */}
        <div>
          <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wide mb-3">
            {ar ? 'وصول سريع' : 'Accès rapide'}
          </h2>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            {[
              { to: '/pos', icon: ShoppingCart, label: ar ? 'نقطة البيع' : 'Point de Vente', color: 'primary' },
              { to: '/expenses', icon: TrendingDown, label: ar ? 'المصاريف' : 'Dépenses', color: 'red' },
              { to: '/customer-debts', icon: CreditCard, label: ar ? 'ديون الزبائن' : 'Dettes clients', color: 'amber' },
              { to: '/products?stock_filter=low', icon: Package, label: ar ? 'مخزون منخفض' : 'Stock bas', color: 'orange',
                badge: stats.low_stock_count || 0 },
            ].map(({ to, icon: Icon, label, color, badge }) => (
              <Link key={to} to={to}>
                <Card className="border-0 shadow-sm hover:shadow-md transition-all hover:scale-105 cursor-pointer h-full">
                  <CardContent className="p-4 flex flex-col items-center gap-2 text-center">
                    <div className={`p-2.5 rounded-xl bg-${color === 'primary' ? 'primary' : color}-100 dark:bg-${color}-950/30 relative`}>
                      <Icon className={`h-5 w-5 ${color === 'primary' ? 'text-primary-foreground' : `text-${color}-600`}`}
                        style={color === 'primary' ? { color: 'hsl(var(--primary-foreground))' } : {}} />
                      {badge > 0 && (
                        <span className="absolute -top-1 -end-1 h-4 w-4 text-[10px] bg-red-500 text-white rounded-full flex items-center justify-center font-bold">
                          {badge}
                        </span>
                      )}
                    </div>
                    <span className="text-xs font-medium text-muted-foreground">{label}</span>
                  </CardContent>
                </Card>
              </Link>
            ))}
          </div>
        </div>

        {/* ── Stock alert ── */}
        {stats.low_stock_count > 0 && (
          <Card className="border-0 shadow-sm border-l-4 border-l-orange-500 bg-orange-50 dark:bg-orange-950/20">
            <CardContent className="p-4 flex items-center justify-between">
              <div className="flex items-center gap-3">
                <AlertTriangle className="h-5 w-5 text-orange-600" />
                <div>
                  <p className="font-semibold text-orange-700 dark:text-orange-400">
                    {ar
                      ? `${stats.low_stock_count} منتج تحت الحد الأدنى للمخزون`
                      : `${stats.low_stock_count} produits sous le seuil minimum`
                    }
                  </p>
                  <p className="text-xs text-orange-600/80 dark:text-orange-400/60">
                    {ar ? 'يجب إعادة التزود قريباً' : 'Réapprovisionnement nécessaire'}
                  </p>
                </div>
              </div>
              <Link to="/products?stock_filter=low">
                <Button size="sm" variant="outline" className="gap-1 border-orange-300 text-orange-700 hover:bg-orange-100">
                  {ar ? 'عرض' : 'Voir'} <Arrow />
                </Button>
              </Link>
            </CardContent>
          </Card>
        )}

      </div>
    </Layout>
  );
}
