import { useState, useEffect, useCallback, useRef } from 'react';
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

const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : (Number(v) || 0));

const saleRemaining = (s) => {
  if (s.remaining !== null && s.remaining !== undefined && s.remaining !== '' && Number.isFinite(Number(s.remaining))) {
    return Math.max(0, Number(s.remaining));
  }
  return Math.max(0, num(s.total) - num(s.paid_amount));
};

const sumOf = (rows, fn) => rows.reduce((acc, r) => acc + fn(r), 0);

export default function DailyReportPage() {
  const { language, isRTL: _isRTL } = useLanguage();
  const { formatCurrency } = useDateFormat();
  const ar = language === 'ar';

  const [initialLoading, setInitialLoading] = useState(true);
  const [rangeLoading, setRangeLoading] = useState(false);
  const [salesStats, setSalesStats] = useState({ today: { total: 0, count: 0 }, month: { total: 0, count: 0 } });
  const [profitStats, setProfitStats] = useState({ monthly_revenue: 0, monthly_expenses: 0, monthly_purchase_cost: 0, monthly_profit: 0 });
  const [cashBoxes, setCashBoxes] = useState([]);
  const [stats, setStats] = useState({ low_stock_count: 0, total_products: 0, total_customers: 0 });
  const [todayData, setTodayData] = useState(null);
  const [todayFull, setTodayFull] = useState(null);
  const [rangeData, setRangeData] = useState(null);
  const [rangePreset, setRangePreset] = useState('today');
  const [fromDate, setFromDate] = useState(() => localDateKey());
  const [toDate, setToDate] = useState(() => localDateKey());
  const [appliedFrom, setAppliedFrom] = useState(() => localDateKey());
  const [appliedTo, setAppliedTo] = useState(() => localDateKey());
  const [lastUpdated, setLastUpdated] = useState(null);

  // p670: sequence guards — a slower response from an older preset can never
  // overwrite the data of a newer selection.
  const fixedSeqRef = useRef(0);
  const rangeSeqRef = useRef(0);

  const fetchFixedData = useCallback(async () => {
    const seq = ++fixedSeqRef.current;
    try {
      const todayKey = localDateKey();
      const [todayReportRes, fullRes, salesStatsRes, profitRes, cashRes, statsRes] = await Promise.allSettled([
        apiClient.get(`/reports/period?start_date=${todayKey}&end_date=${todayKey}`),
        apiClient.get(`/reports/daily-full?date=${todayKey}`),
        apiClient.get('/dashboard/sales-stats'),
        apiClient.get('/dashboard/profit-stats'),
        apiClient.get('/cash-boxes'),
        apiClient.get('/stats'),
      ]);
      if (seq !== fixedSeqRef.current) return;
      if (todayReportRes.status === 'fulfilled') setTodayData(todayReportRes.value.data || {});
      if (fullRes.status === 'fulfilled') setTodayFull(fullRes.value.data || null);
      if (salesStatsRes.status === 'fulfilled') setSalesStats(salesStatsRes.value.data || { today: { total: 0, count: 0 }, month: { total: 0, count: 0 } });
      if (profitRes.status === 'fulfilled') setProfitStats(profitRes.value.data || {});
      if (cashRes.status === 'fulfilled') setCashBoxes(cashRes.value.data || []);
      if (statsRes.status === 'fulfilled') setStats(statsRes.value.data || {});
    } finally {
      if (seq === fixedSeqRef.current) setInitialLoading(false);
    }
  }, []);

  const fetchRangeData = useCallback(async () => {
    const seq = ++rangeSeqRef.current;
    setRangeLoading(true);
    try {
      const b = periodBounds(rangePreset, appliedFrom, appliedTo);
      const res = await apiClient.get(`/reports/period?start_date=${b.fromKey}&end_date=${b.toKey}`);
      if (seq !== rangeSeqRef.current) return;
      setRangeData(res.data || {});
      setLastUpdated(new Date());
    } catch (e) {
      console.error('Daily report period load failed', e);
    } finally {
      if (seq === rangeSeqRef.current) setRangeLoading(false);
    }
  }, [rangePreset, appliedFrom, appliedTo]);

  useEffect(() => { fetchFixedData(); }, [fetchFixedData]);
  useEffect(() => { fetchRangeData(); }, [fetchRangeData]);

  const todayStr = new Date().toLocaleDateString(ar ? 'ar-DZ' : 'fr-FR', {
    weekday: 'long', year: 'numeric', month: 'long', day: 'numeric',
  });
  const todayKey = localDateKey();

  const totalCash = cashBoxes.reduce((sum, b) => sum + (b.balance || 0), 0);
  const periodLabelFull = (() => { try { const b = periodBounds(rangePreset, appliedFrom, appliedTo); return `${b.fromKey} — ${b.toKey}`; } catch (_e) { return ''; } })();
  const presetNames = {
    today: ar ? 'اليوم' : "Aujourd'hui",
    yesterday: ar ? 'الأمس' : 'Hier',
    week: ar ? 'الأسبوع (آخر 7 أيام)' : '7 derniers jours',
    month: ar ? 'هذا الشهر' : 'Ce mois',
    custom: ar ? 'الفترة المخصصة' : 'Période personnalisée',
  };
  const presetName = presetNames[rangePreset] || '';

  const periodSales = rangeData?.sales || [];
  const pRevenue = rangeData ? num(rangeData.profit?.total_revenue ?? sumOf(periodSales, s => num(s.total))) : 0;
  const pPaid = rangeData ? num(rangeData.paid_total ?? sumOf(periodSales, s => num(s.paid_amount))) : 0;
  const pDebt = rangeData ? num(rangeData.remaining_debt ?? sumOf(periodSales, saleRemaining)) : 0;
  const pExpenses = rangeData ? num(rangeData.expenses_total) : 0;
  const pGross = rangeData ? num(rangeData.profit?.gross_profit) : 0;
  const pNetAfterExp = Math.round((pRevenue - pExpenses) * 100) / 100;
  const pNetProfit = Math.round((pGross - pExpenses) * 100) / 100;

  const tSales = todayData?.sales || [];
  const tRevenue = todayData ? num(todayData.profit?.total_revenue ?? sumOf(tSales, s => num(s.total))) : 0;
  const tPaid = todayData ? num(todayData.paid_total ?? sumOf(tSales, s => num(s.paid_amount))) : 0;
  const tDebt = todayData ? num(todayData.remaining_debt ?? sumOf(tSales, saleRemaining)) : 0;
  const tExpenses = todayData ? num(todayData.expenses_total) : 0;

  const monthProfit = num(profitStats.monthly_profit);
  const monthSales = num(salesStats.month?.total ?? profitStats.monthly_revenue);

  if (initialLoading) {
    return (
      <Layout>
        <div className="flex items-center justify-center min-h-[60vh]">
          <div className="spinner" />
        </div>
      </Layout>
    );
  }

  const Arrow = () => ar ? <ArrowLeft className="h-4 w-4" /> : <ArrowRight className="h-4 w-4" />;

  const fmtRowDate = (value) => {
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return '';
    return `${String(d.getDate()).padStart(2, '0')}/${String(d.getMonth() + 1).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  };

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
          <Button variant="outline" size="sm" onClick={() => { fetchFixedData(); fetchRangeData(); }} className="gap-2 self-start sm:self-auto" data-testid="daily-report-refresh">
            <RefreshCw className={`h-4 w-4 ${rangeLoading ? 'animate-spin' : ''}`} />
            {lastUpdated && (
              <span className="text-xs text-muted-foreground">
                {lastUpdated.toLocaleTimeString(ar ? 'ar-DZ' : 'fr-FR', { timeStyle: 'short' })}
              </span>
            )}
          </Button>
        </div>

        {/* Period controls */}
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
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-primary/5 px-3 py-2">
            <p className="text-sm font-bold text-primary" data-testid="dr-active-period-label">
              {ar ? 'الفترة المعروضة في القسم التالي: ' : 'Période affichée : '}{presetName}
            </p>
            <span className="text-xs font-semibold text-muted-foreground font-mono" dir="ltr" data-testid="dr-active-period-range">{periodLabelFull}</span>
          </div>
        </div>

        {/* ── ZONE A: Selected-period report (ALL figures here follow the preset) ── */}
        <div className="space-y-4" data-testid="dr-period-section" data-range-loading={rangeLoading ? 'true' : 'false'}>
          <div className="flex items-center justify-between flex-wrap gap-2">
            <h2 className="text-base font-bold flex items-center gap-2">
              <ShoppingCart className="h-4 w-4 text-primary" />
              {ar ? `ملخص الفترة المحددة (${presetName})` : `Résumé de la période (${presetName})`}
            </h2>
            {rangeLoading && <span className="text-xs text-muted-foreground font-semibold">{ar ? 'جارٍ تحديث أرقام الفترة...' : 'Mise à jour...'}</span>}
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            {[
              {
                testid: 'dr-period-sales',
                label: ar ? `إجمالي مبيعات الفترة` : 'Total ventes période',
                value: pRevenue,
                text: `${formatCurrency(pRevenue)}`,
                icon: ShoppingCart, color: 'emerald',
                sub: `${periodSales.length} ${ar ? 'عملية في الفترة' : 'opérations'}`,
              },
              {
                testid: 'dr-period-paid',
                label: ar ? 'المبلغ المحصّل من هذه المبيعات' : 'Montant encaissé (période)',
                value: pPaid,
                text: `${formatCurrency(pPaid)}`,
                icon: Banknote, color: 'blue',
                sub: ar ? 'نقداً + بنك (حسب الفواتير)' : 'Cash + Virement',
              },
              {
                testid: 'dr-period-debt',
                label: ar ? 'ديون مبيعات الفترة (غير المحصّل)' : 'Créances de la période',
                value: pDebt,
                text: `${formatCurrency(pDebt)}`,
                icon: CreditCard, color: 'amber',
                sub: `${periodSales.filter(s => saleRemaining(s) > 0.01).length} ${ar ? 'فاتورة عليها باقي' : 'factures à crédit'}`,
              },
              {
                testid: 'dr-period-expenses',
                label: ar ? 'مصاريف الفترة' : 'Dépenses de la période',
                value: pExpenses,
                text: `${formatCurrency(pExpenses)}`,
                icon: TrendingDown, color: 'red',
                sub: `${rangeData?.expenses_count || 0} ${ar ? 'مصروف مسجّل' : 'dépenses'}`,
              },
            ].map(({ testid, label, value, text, icon: Icon, color, sub }) => (
              <Card key={testid} className="border-0 shadow-sm hover:shadow-md transition-shadow" data-testid={testid} data-value={value.toFixed(2)}>
                <CardContent className="p-4">
                  <div className={`p-2 rounded-lg bg-${color}-100 dark:bg-${color}-950/30 w-fit mb-2`}>
                    <Icon className={`h-4 w-4 text-${color}-600`} />
                  </div>
                  <p className="text-xs text-muted-foreground mb-0.5 font-semibold">{label}</p>
                  <p className={`text-xl font-bold text-${color}-600`}>{text}</p>
                  {sub && <p className="text-xs text-muted-foreground mt-0.5">{sub}</p>}
                </CardContent>
              </Card>
            ))}
          </div>

          {/* Period profit breakdown — transparent formulas */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <Card className={`border-0 shadow-sm border-l-4 ${pGross >= 0 ? 'border-l-emerald-500' : 'border-l-red-500'}`} data-testid="dr-period-gross" data-value={pGross.toFixed(2)}>
              <CardContent className="p-4">
                <div className="flex items-center gap-2 mb-2">
                  <Equal className={`h-4 w-4 ${pGross >= 0 ? 'text-emerald-600' : 'text-red-600'}`} />
                  <span className="text-xs text-muted-foreground font-semibold">{ar ? 'مجمل ربح الفترة (ربح البضاعة)' : 'Marge brute période'}</span>
                </div>
                <p className={`text-2xl font-bold ${pGross >= 0 ? 'text-emerald-600' : 'text-red-600'}`}>{pGross >= 0 ? '+' : ''}{formatCurrency(pGross)}</p>
                <p className="text-xs text-muted-foreground mt-1">{ar ? 'المبيعات − تكلفة البضاعة المباعة' : 'Ventes − coût marchandises'}</p>
              </CardContent>
            </Card>
            <Card className={`border-0 shadow-sm border-l-4 ${pNetProfit >= 0 ? 'border-l-purple-500' : 'border-l-red-500'}`} data-testid="dr-period-profit-net" data-value={pNetProfit.toFixed(2)}>
              <CardContent className="p-4">
                <div className="flex items-center gap-2 mb-2">
                  <Wallet className={`h-4 w-4 ${pNetProfit >= 0 ? 'text-purple-600' : 'text-red-600'}`} />
                  <span className="text-xs text-muted-foreground font-semibold">{ar ? 'صافي ربح الفترة' : 'Bénéfice net période'}</span>
                </div>
                <p className={`text-2xl font-bold ${pNetProfit >= 0 ? 'text-purple-600' : 'text-red-600'}`}>{pNetProfit >= 0 ? '+' : ''}{formatCurrency(pNetProfit)}</p>
                <p className="text-xs text-muted-foreground mt-1">{ar ? 'مجمل الربح − مصاريف الفترة' : 'Marge brute − dépenses'}</p>
              </CardContent>
            </Card>
            <Card className={`border-0 shadow-sm border-l-4 ${pNetAfterExp >= 0 ? 'border-l-blue-500' : 'border-l-red-500'}`} data-testid="dr-period-net" data-value={pNetAfterExp.toFixed(2)}>
              <CardContent className="p-4">
                <div className="flex items-center gap-2 mb-2">
                  <TrendingUp className={`h-4 w-4 ${pNetAfterExp >= 0 ? 'text-blue-600' : 'text-red-600'}`} />
                  <span className="text-xs text-muted-foreground font-semibold">{ar ? 'المبيعات بعد خصم المصاريف' : 'Ventes moins dépenses'}</span>
                </div>
                <p className={`text-2xl font-bold ${pNetAfterExp >= 0 ? 'text-blue-600' : 'text-red-600'}`}>{pNetAfterExp >= 0 ? '+' : ''}{formatCurrency(pNetAfterExp)}</p>
                <p className="text-xs text-muted-foreground mt-1">{ar ? 'المبيعات − المصاريف (قبل تكلفة البضاعة)' : 'Ventes − dépenses (avant coût marchandises)'}</p>
              </CardContent>
            </Card>
          </div>

          {/* Period sales list */}
          <Card className="border-0 shadow-sm">
            <CardHeader className="pb-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <CardTitle className="text-sm font-semibold flex items-center gap-2">
                  <Receipt className="h-4 w-4 text-primary" />
                  {ar ? 'مبيعات وطلبات الفترة المحددة' : 'Ventes et commandes de la période'}
                  <Badge variant="secondary" data-testid="period-sales-count">{periodSales.length}</Badge>
                </CardTitle>
                <div className="text-sm font-bold text-primary" data-testid="period-sales-total" data-value={pRevenue.toFixed(2)}>
                  {ar ? 'مجموع القائمة: ' : 'Total: '}{formatCurrency(pRevenue)}
                </div>
              </div>
            </CardHeader>
            <CardContent>
              {periodSales.length === 0 ? (
                <div className="text-center py-6 text-muted-foreground text-sm">
                  <Receipt className="h-8 w-8 mx-auto mb-2 opacity-30" />
                  {ar ? 'لا توجد طلبات أو مبيعات في هذه الفترة' : 'Aucune vente sur cette période'}
                </div>
              ) : (
                <>
                  <div className="space-y-1.5 max-h-96 overflow-y-auto" data-testid="period-sales-list">
                    {periodSales.slice(0, 500).map(sale => (
                      <div key={sale.id} className="flex items-center gap-2 p-2 rounded-lg hover:bg-muted/30 transition-colors text-sm" data-testid="period-sale-row" data-sale-id={sale.id}>
                        <span className="font-mono text-xs text-muted-foreground">{sale.invoice_number || sale.code || ''}</span>
                        <span className="flex-1 truncate text-muted-foreground">
                          {sale.customer_name || (ar ? 'عابر' : 'Client')}
                        </span>
                        <span className="text-xs text-muted-foreground whitespace-nowrap" dir="ltr">{fmtRowDate(sale.created_at)}</span>
                        <span className="font-semibold text-primary whitespace-nowrap">{formatCurrency(num(sale.total))}</span>
                        {saleRemaining(sale) > 0.01 && (
                          <Badge className="bg-amber-100 text-amber-700 text-[10px] px-1">
                            {ar ? 'دين' : 'Crédit'}: {saleRemaining(sale).toFixed(0)}
                          </Badge>
                        )}
                      </div>
                    ))}
                  </div>
                  {periodSales.length > 500 && (
                    <p className="text-xs text-muted-foreground mt-2">
                      {ar ? `يعرض أول 500 سطر من أصل ${periodSales.length} — المجاميع أعلاه محسوبة على كل الفترة.` : `Premières 500 lignes sur ${periodSales.length} — les totaux portent sur toute la période.`}
                    </p>
                  )}
                </>
              )}
              <Link to="/sales">
                <Button variant="ghost" size="sm" className="w-full mt-2 gap-1 text-muted-foreground">
                  {ar ? 'كل المبيعات' : 'Toutes les ventes'} <Arrow />
                </Button>
              </Link>
            </CardContent>
          </Card>
        </div>

        {/* ── ZONE B: Fixed today / month reference (explicitly NOT tied to the period filter) ── */}
        <div className="rounded-xl border border-dashed border-muted-foreground/30 p-4 space-y-5 bg-muted/10" data-testid="daily-today-only-section">
          <h2 className="text-sm font-bold text-muted-foreground">
            {ar ? 'مؤشرات اليوم والشهر الحالي (ثابتة — لا تتغير مع أزرار الفترة أعلاه)' : 'Indicateurs du jour et du mois (fixes — indépendants de la période choisie)'}
          </h2>

          {/* Fixed 4 today-only cards */}
          <div>
            <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wide mb-2">
              {ar ? 'اليوم فقط' : "Aujourd'hui uniquement"}
            </h3>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              {[
                { testid: 'dr-today-sales-fixed', label: ar ? 'إجمالي مبيعات اليوم' : 'Ventes du jour', val: tRevenue, color: 'text-emerald-600', sub: `${tSales.length} ${ar ? 'عملية اليوم' : "op. aujourd'hui"}` },
                { testid: 'dr-today-paid-fixed', label: ar ? 'المبلغ المحصّل اليوم' : 'Encaissé aujourd\'hui', val: tPaid, color: 'text-blue-600', sub: ar ? 'من فواتير اليوم' : "factures du jour" },
                { testid: 'dr-today-debt-fixed', label: ar ? 'ديون اليوم' : 'Créances du jour', val: tDebt, color: 'text-amber-600', sub: `${tSales.filter(s => saleRemaining(s) > 0.01).length} ${ar ? 'فواتير' : 'factures'}` },
                { testid: 'dr-today-expenses-fixed', label: ar ? 'مصاريف اليوم' : 'Dépenses du jour', val: tExpenses, color: 'text-red-600', sub: ar ? 'مصاريف اليوم فقط' : 'du jour uniquement' },
              ].map(({ testid, label, val, color, sub }) => (
                <Card key={testid} className="border-0 shadow-sm bg-card" data-testid={testid} data-value={val.toFixed(2)}>
                  <CardContent className="p-3.5">
                    <p className="text-xs text-muted-foreground mb-1 font-semibold">{label}</p>
                    <p className={`text-lg font-bold ${color}`}>{formatCurrency(val)}</p>
                    <p className="text-xs text-muted-foreground mt-0.5">{sub}</p>
                  </CardContent>
                </Card>
              ))}
            </div>
          </div>

          {/* All business lines today */}
          {todayFull && (
            <div data-testid="daily-full-report">
              <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wide mb-2">
                {ar ? `كل الأنشطة — اليوم (${todayFull.date || todayKey})` : `Toutes les activités du jour (${todayFull.date || todayKey})`}
              </h3>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                <Card className="border-0 shadow-sm bg-card" data-testid="dr-pos-card">
                  <CardContent className="p-4 space-y-1.5">
                    <div className="flex items-center gap-2 mb-1">
                      <div className="p-2 rounded-lg bg-emerald-100 dark:bg-emerald-950/30 w-fit"><ShoppingCart className="h-4 w-4 text-emerald-600" /></div>
                      <span className="font-semibold text-sm">{ar ? 'مبيعات المخزون (POS)' : 'Ventes stock (POS)'}</span>
                    </div>
                    <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'المبيعات' : 'Ventes'}</span><span className="font-bold">{formatCurrency(todayFull.pos?.total || 0)}</span></div>
                    <div className="flex justify-between text-xs"><span className="text-muted-foreground">{todayFull.pos?.count || 0} {ar ? 'عملية' : 'op.'}</span><span className="text-emerald-600">{ar ? 'ربح البضاعة' : 'marge'}: {formatCurrency(todayFull.pos?.profit || 0)}</span></div>
                    <div className="flex justify-between text-xs"><span className="text-amber-600">{ar ? 'دين' : 'crédit'}: {formatCurrency(todayFull.pos?.debt || 0)}</span><span className="text-muted-foreground">{ar ? 'مرتجع' : 'retours'}: {todayFull.pos?.returned_count || 0}</span></div>
                  </CardContent>
                </Card>
                <Card className="border-0 shadow-sm bg-card" data-testid="dr-ecom-card">
                  <CardContent className="p-4 space-y-1.5">
                    <div className="flex items-center gap-2 mb-1">
                      <div className="p-2 rounded-lg bg-blue-100 dark:bg-blue-950/30 w-fit"><Globe className="h-4 w-4 text-blue-600" /></div>
                      <span className="font-semibold text-sm">{ar ? 'المتجر الإلكتروني' : 'Boutique en ligne'}</span>
                    </div>
                    <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'طلبات جديدة' : 'Nouvelles cmd'}</span><span className="font-bold">{todayFull.ecom?.new_count || 0} ({formatCurrency(todayFull.ecom?.new_total || 0)})</span></div>
                    <div className="flex justify-between text-xs"><span className="text-emerald-600">{ar ? 'سُلّمت اليوم' : 'livrées'}: {todayFull.ecom?.delivered_count || 0}</span><span className="text-emerald-600">{formatCurrency(todayFull.ecom?.delivered_total || 0)}</span></div>
                    <div className="flex justify-between text-xs"><span className="text-blue-600">{ar ? 'قيد التوصيل' : 'en transit'}: {todayFull.ecom?.in_transit_count || 0} ({formatCurrency(todayFull.ecom?.in_transit_total || 0)})</span><span className="text-red-600">{ar ? 'ملغي/مرتجع' : 'annul./ret.'}: {(todayFull.ecom?.cancelled_today || 0) + (todayFull.ecom?.refunded_today || 0)}</span></div>
                  </CardContent>
                </Card>
                <Card className="border-0 shadow-sm bg-card" data-testid="dr-recharge-card">
                  <CardContent className="p-4 space-y-1.5">
                    <div className="flex items-center gap-2 mb-1">
                      <div className="p-2 rounded-lg bg-teal-100 dark:bg-teal-950/30 w-fit"><Smartphone className="h-4 w-4 text-teal-600" /></div>
                      <span className="font-semibold text-sm">{ar ? 'شحن الرصيد' : 'Recharge'}</span>
                    </div>
                    <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'المبيعات' : 'Ventes'}</span><span className="font-bold">{formatCurrency(todayFull.recharge?.amount || 0)}</span></div>
                    <div className="flex justify-between text-xs"><span className="text-muted-foreground">{todayFull.recharge?.count || 0} {ar ? 'عملية' : 'op.'}</span><span className="text-emerald-600">{ar ? 'ربح' : 'profit'}: {formatCurrency(todayFull.recharge?.profit || 0)}</span></div>
                  </CardContent>
                </Card>
                <Card className="border-0 shadow-sm bg-card" data-testid="dr-digital-card">
                  <CardContent className="p-4 space-y-1.5">
                    <div className="flex items-center gap-2 mb-1">
                      <div className="p-2 rounded-lg bg-purple-100 dark:bg-purple-950/30 w-fit"><Tv className="h-4 w-4 text-purple-600" /></div>
                      <span className="font-semibold text-sm">{ar ? 'الخدمات الرقمية / IPTV' : 'Services digitaux / IPTV'}</span>
                    </div>
                    <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'المداخيل' : 'Revenus'}</span><span className="font-bold">{formatCurrency(todayFull.digital?.revenue || 0)}</span></div>
                    <div className="flex justify-between text-xs"><span className="text-muted-foreground">{todayFull.digital?.completed_count || 0} {ar ? 'مكتمل' : 'complétées'}</span><span className="text-amber-600">{todayFull.digital?.pending_count || 0} {ar ? 'معلّق' : 'en attente'}</span></div>
                  </CardContent>
                </Card>
                <Card className="border-0 shadow-sm bg-card" data-testid="dr-repairs-card">
                  <CardContent className="p-4 space-y-1.5">
                    <div className="flex items-center gap-2 mb-1">
                      <div className="p-2 rounded-lg bg-orange-100 dark:bg-orange-950/30 w-fit"><Wrench className="h-4 w-4 text-orange-600" /></div>
                      <span className="font-semibold text-sm">{ar ? 'الصيانة' : 'Réparations'}</span>
                    </div>
                    <div className="flex justify-between text-sm"><span className="text-muted-foreground">{ar ? 'مداخيل التسليم' : 'Revenus livrés'}</span><span className="font-bold">{formatCurrency(todayFull.repairs?.revenue || 0)}</span></div>
                    <div className="flex justify-between text-xs"><span className="text-muted-foreground">{ar ? 'استلام اليوم' : 'reçus'}: {todayFull.repairs?.received_today || 0} · {ar ? 'تسليم' : 'livrés'}: {todayFull.repairs?.delivered_today || 0}</span><span className="text-blue-600">{ar ? 'قيد العمل' : 'en cours'}: {todayFull.repairs?.in_progress || 0}</span></div>
                  </CardContent>
                </Card>
                <Card className="border-0 shadow-sm bg-card border-l-4 border-l-primary" data-testid="dr-total-card">
                  <CardContent className="p-4 space-y-1.5">
                    <div className="flex items-center gap-2 mb-1">
                      <div className="p-2 rounded-lg bg-primary/10 w-fit"><Wallet className="h-4 w-4 text-primary" /></div>
                      <span className="font-semibold text-sm">{ar ? 'إجمالي دخل اليوم (كل الأنشطة)' : 'Revenu total du jour'}</span>
                    </div>
                    <p className="text-2xl font-bold text-primary">{formatCurrency(todayFull.total_revenue || 0)}</p>
                    <div className="flex justify-between text-xs"><span className="text-muted-foreground">{ar ? 'رأس المال' : 'Capital'}: {formatCurrency(todayFull.capital || 0)}</span><span className="text-red-600">{ar ? 'مصاريف اليوم' : 'dép.'}: {formatCurrency(todayFull.expenses?.total || 0)}</span></div>
                  </CardContent>
                </Card>
              </div>
            </div>
          )}

          {/* Month cards — now consistent with each other */}
          <div>
            <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wide mb-2">
              {ar ? 'الشهر الحالي حتى اليوم' : 'Mois en cours à ce jour'}
            </h3>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <Card className="border-0 shadow-sm bg-card" data-testid="month-sales-card" data-value={monthSales.toFixed(2)}>
                <CardContent className="p-4">
                  <div className="flex items-center gap-2 mb-2">
                    <TrendingUp className="h-4 w-4 text-blue-600" />
                    <span className="text-xs text-muted-foreground font-semibold">{ar ? 'مبيعات الشهر' : 'Ventes du mois'}</span>
                  </div>
                  <p className="text-2xl font-bold text-blue-600">{formatCurrency(monthSales)}</p>
                  <p className="text-xs text-muted-foreground mt-1">{salesStats.month?.count || 0} {ar ? 'عملية' : 'opérations'}</p>
                </CardContent>
              </Card>
              <Card className="border-0 shadow-sm bg-card" data-testid="month-expenses-card" data-value={num(profitStats.monthly_expenses).toFixed(2)}>
                <CardContent className="p-4">
                  <div className="flex items-center gap-2 mb-2">
                    <TrendingDown className="h-4 w-4 text-red-600" />
                    <span className="text-xs text-muted-foreground font-semibold">{ar ? 'مصاريف الشهر' : 'Dépenses du mois'}</span>
                  </div>
                  <p className="text-2xl font-bold text-red-600">{formatCurrency(num(profitStats.monthly_expenses))}</p>
                  <p className="text-xs text-muted-foreground mt-1">{ar ? 'من بداية الشهر إلى اليوم' : 'du 1er du mois à aujourd\'hui'}</p>
                </CardContent>
              </Card>
              <Card className={`border-0 shadow-sm bg-card border-l-4 ${monthProfit >= 0 ? 'border-l-purple-500' : 'border-l-red-500'}`} data-testid="month-profit-card" data-value={monthProfit.toFixed(2)}>
                <CardContent className="p-4">
                  <div className="flex items-center gap-2 mb-2">
                    <Wallet className={`h-4 w-4 ${monthProfit >= 0 ? 'text-purple-600' : 'text-red-600'}`} />
                    <span className="text-xs text-muted-foreground font-semibold">{ar ? 'صافي ربح الشهر' : 'Bénéfice net du mois'}</span>
                  </div>
                  <p className={`text-2xl font-bold ${monthProfit >= 0 ? 'text-purple-600' : 'text-red-600'}`}>{monthProfit >= 0 ? '+' : ''}{formatCurrency(monthProfit)}</p>
                  <p className="text-xs text-muted-foreground mt-1">
                    {ar ? 'المبيعات' : 'Ventes'} ({formatCurrency(num(profitStats.monthly_revenue))}) − {ar ? 'التكلفة' : 'coût'} ({formatCurrency(num(profitStats.monthly_purchase_cost))}) − {ar ? 'المصاريف' : 'dép.'} ({formatCurrency(num(profitStats.monthly_expenses))})
                  </p>
                </CardContent>
              </Card>
            </div>
          </div>

          {/* Cash boxes (live point-in-time balances) */}
          <div>
            <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wide mb-2">
              {ar ? 'الأرصدة الحالية للصناديق (رصيد لحظي)' : 'Soldes actuels des caisses'}
            </h3>
            <Card className="border-0 shadow-sm bg-card max-w-xl">
              <CardContent className="p-4 space-y-2">
                {cashBoxes.length === 0 ? (
                  <p className="text-sm text-muted-foreground">{ar ? 'لا توجد صناديق' : 'Aucune caisse'}</p>
                ) : (
                  <>
                    {cashBoxes.map(box => (
                      <div key={box.id} className="flex items-center justify-between p-2.5 bg-muted/30 rounded-lg">
                        <span className="text-sm font-medium">{box.name}</span>
                        <span className={`font-bold text-sm ${(box.balance || 0) < 0 ? 'text-red-600' : 'text-emerald-600'}`}>
                          {formatCurrency(box.balance || 0)}
                        </span>
                      </div>
                    ))}
                    <div className="flex items-center justify-between pt-2 border-t font-semibold">
                      <span className="text-sm">{ar ? 'الإجمالي' : 'Total'}</span>
                      <span className="text-primary">{formatCurrency(totalCash)}</span>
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
          </div>
        </div>

        {/* ── Quick links ── */}
        <div>
          <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wide mb-3">
            {ar ? 'وصول سريع' : 'Accès rapide'}
          </h2>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            {[
              { to: '/pos', icon: ShoppingCart, label: ar ? 'نقطة البيع' : 'Point de Vente' },
              { to: '/costs?section=expenses', icon: TrendingDown, label: ar ? 'المصاريف' : 'Dépenses' },
              { to: '/customer-debts', icon: CreditCard, label: ar ? 'ديون الزبائن' : 'Dettes clients' },
              { to: '/products?stock_filter=low', icon: Package, label: ar ? 'مخزون منخفض' : 'Stock bas', badge: stats.low_stock_count || 0 },
            ].map(({ to, icon: Icon, label, badge }) => (
              <Link key={to} to={to}>
                <Card className="border-0 shadow-sm hover:shadow-md transition-all hover:scale-105 cursor-pointer h-full">
                  <CardContent className="p-4 flex flex-col items-center gap-2 text-center">
                    <div className="p-2.5 rounded-xl bg-primary/10 relative">
                      <Icon className="h-5 w-5 text-primary" />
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
