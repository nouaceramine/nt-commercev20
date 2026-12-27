import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import {
  AlertTriangle, BarChart3, Calculator, CheckCircle2, ClipboardList,
  Database, RefreshCw, Save, Settings, ShieldAlert,
} from 'lucide-react';
import apiClient from '../lib/apiClient';
import ProfitabilityPanel from './ProfitabilityPanel';
import OperationsPanel from './OperationsPanel';
import DailyOperationsPanel from './DailyOperationsPanel';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { Layout } from '../components/Layout';
import { LoadingState } from '../components/LoadingState';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Badge } from '../components/ui/badge';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../components/ui/select';

const REASONS = ['unclassified', 'waste', 'theft', 'portioning', 'count_error', 'unrecorded_purchase', 'supplier_measurement', 'other'];
const REASON_AR = {
  unclassified: 'غير مصنّف', waste: 'هالك', theft: 'فقد/سرقة', portioning: 'زيادة الحصص',
  count_error: 'خطأ جرد', unrecorded_purchase: 'شراء غير مسجل',
  supplier_measurement: 'اختلاف قياس المورد', other: 'سبب آخر',
};
const REASON_FR = {
  unclassified: 'Non classé', waste: 'Perte', theft: 'Vol/perte', portioning: 'Sur-portion',
  count_error: 'Erreur de comptage', unrecorded_purchase: 'Achat non saisi',
  supplier_measurement: 'Mesure fournisseur', other: 'Autre',
};

export default function CostControlPage({ embedded = false }) {
  const PageWrapper = embedded ? 'div' : Layout;
  const { language } = useLanguage();
  const ar = language === 'ar';
  const [periodType, setPeriodType] = useState('daily');
  const [activeView, setActiveView] = useState('inventory');
  const [anchorDate, setAnchorDate] = useState(new Date().toISOString().slice(0, 10));
  const [reports, setReports] = useState([]);
  const [report, setReport] = useState(null);
  const [settings, setSettings] = useState(null);
  const [settingsForm, setSettingsForm] = useState(null);
  const [showSettings, setShowSettings] = useState(false);
  const [quality, setQuality] = useState({ count: 0, items: [] });
  const [plan, setPlan] = useState(null);
  const [families, setFamilies] = useState([]);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);
  const [classifying, setClassifying] = useState('');
  const [notes, setNotes] = useState({});

  const number = (value, digits = 2) => Number(value ?? 0).toLocaleString(ar ? 'ar-DZ' : 'fr-FR', { maximumFractionDigits: digits });
  const dateTime = (value) => value ? new Date(value).toLocaleString(ar ? 'ar-DZ' : 'fr-FR') : '—';
  const periodLabel = (type) => ({ daily: ar ? 'يومي' : 'Quotidien', weekly: ar ? 'أسبوعي' : 'Hebdomadaire', monthly: ar ? 'شهري' : 'Mensuel' }[type]);
  const statusLabel = (status) => ({
    measured: ar ? 'مقيس' : 'Mesuré', provisional: ar ? 'مؤقت' : 'Provisoire', incomplete: ar ? 'غير مكتمل' : 'Incomplet',
  }[status] || status);

  const loadReport = useCallback(async (id) => {
    if (!id) { setReport(null); return; }
    const response = await apiClient.get(`/cost-control/reports/${id}`);
    setReport(response.data);
    setNotes(Object.fromEntries((response.data.rows || []).map(row => [row.product_id, row.reason_note || ''])));
  }, []);

  const loadData = useCallback(async (selectedPeriod = periodType) => {
    setLoading(true);
    try {
      const [reportsRes, settingsRes, qualityRes, planRes, familiesRes] = await Promise.all([
        apiClient.get(`/cost-control/reports?period_type=${selectedPeriod}&limit=30`),
        apiClient.get('/cost-control/settings'),
        apiClient.get('/cost-control/data-quality/purchase-prices'),
        apiClient.get('/cost-control/inventory-plan'),
        apiClient.get('/product-families').catch(() => ({ data: [] })),
      ]);
      setReports(reportsRes.data || []);
      setSettings(settingsRes.data);
      setSettingsForm(settingsRes.data);
      setQuality(qualityRes.data || { count: 0, items: [] });
      setPlan(planRes.data);
      setFamilies(familiesRes.data || []);
      await loadReport(reportsRes.data?.[0]?.id);
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setLoading(false);
    }
  }, [loadReport, periodType]);

  useEffect(() => { loadData(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const changePeriod = async (value) => {
    setPeriodType(value);
    if (activeView === 'inventory') {
      setReport(null);
      await loadData(value);
    }
  };

  const changeView = async (value) => {
    setActiveView(value);
    if (value === 'inventory') await loadData(periodType);
  };

  const generate = async () => {
    setGenerating(true);
    try {
      const response = await apiClient.post('/cost-control/reports/generate', { period_type: periodType, anchor_date: anchorDate });
      setReport(response.data);
      setNotes(Object.fromEntries((response.data.rows || []).map(row => [row.product_id, row.reason_note || ''])));
      const list = await apiClient.get(`/cost-control/reports?period_type=${periodType}&limit=30`);
      setReports(list.data || []);
      toast.success(ar ? 'تم حفظ التقرير بمراجع مصادره' : 'Rapport enregistré avec ses sources');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setGenerating(false);
    }
  };

  const classify = async (row, reason, note) => {
    const key = `${report.id}:${row.product_id}`;
    setClassifying(key);
    try {
      await apiClient.patch(`/cost-control/reports/${report.id}/rows/${row.product_id}`, {
        gap_reason: reason, reason_note: note ?? notes[row.product_id] ?? '',
      });
      setReport(previous => ({
        ...previous,
        rows: previous.rows.map(item => item.product_id === row.product_id ? {
          ...item, gap_reason: reason, reason_note: note ?? notes[item.product_id] ?? '', classified_at: new Date().toISOString(),
        } : item),
      }));
      toast.success(ar ? 'تم تسجيل تصنيف السبب' : 'Cause enregistrée');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setClassifying('');
    }
  };

  const saveSettings = async () => {
    setSavingSettings(true);
    try {
      const numeric = ['gap_warning_pct', 'gap_critical_pct', 'food_cost_target_pct', 'waste_target_pct'].reduce((acc, key) => ({ ...acc, [key]: Number(settingsForm[key]) }), {});
      const response = await apiClient.put('/cost-control/settings', {
        ...settingsForm, ...numeric,
        daily_random_min: Number(settingsForm.daily_random_min), daily_random_max: Number(settingsForm.daily_random_max),
      });
      setSettings(response.data);
      setSettingsForm(response.data);
      setShowSettings(false);
      toast.success(ar ? 'تم حفظ حدود ضبط التكاليف' : 'Seuils enregistrés');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setSavingSettings(false);
    }
  };

  if (loading) return <PageWrapper><LoadingState minHeight="60vh" /></PageWrapper>;

  const food = report?.food_cost;
  const statusClass = report?.status === 'measured' ? 'bg-emerald-100 text-emerald-800' : report?.status === 'provisional' ? 'bg-amber-100 text-amber-800' : 'bg-slate-100 text-slate-700';

  return (
    <PageWrapper>
      <div className="space-y-6 animate-fade-in" data-testid="cost-control-page">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <h1 className="text-3xl font-bold tracking-tight">{ar ? 'ضبط التكاليف والمخزون' : 'Contrôle des coûts & stocks'}</h1>
            <p className="mt-1 text-muted-foreground">{ar ? 'الاستهلاك النظري والفعلي، الفجوات، و Food Cost من لقطات قابلة للتتبع.' : 'Consommation théorique/réelle, écarts et Food Cost traçable.'}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Link to="/inventory-count"><Button variant="outline" className="gap-2"><ClipboardList className="h-4 w-4" />{ar ? 'بدء جرد' : 'Inventaire'}</Button></Link>
            {activeView === 'inventory' && <>
              <Button variant="outline" size="icon" onClick={() => setShowSettings(!showSettings)} data-testid="cost-settings-btn"><Settings className="h-4 w-4" /></Button>
              <Button onClick={generate} disabled={generating} className="gap-2" data-testid="generate-cost-report-btn"><RefreshCw className={`h-4 w-4 ${generating ? 'animate-spin' : ''}`} />{ar ? 'إنشاء التقرير' : 'Générer'}</Button>
            </>}
          </div>
        </div>

        <Card>
          <CardContent className="flex flex-col gap-4 p-4 md:flex-row md:items-end">
            <div className="flex gap-2">
              {['daily', 'weekly', 'monthly'].map(type => <Button key={type} variant={periodType === type ? 'default' : 'outline'} onClick={() => changePeriod(type)} data-testid={`cost-period-${type}`}>{periodLabel(type)}</Button>)}
            </div>
            <div className="md:ms-auto">
              <Label>{ar ? 'اليوم المرجعي' : 'Date de référence'}</Label>
              <Input type="date" value={anchorDate} onChange={event => setAnchorDate(event.target.value)} className="mt-1 w-44" data-testid="cost-anchor-date" />
            </div>
          </CardContent>
        </Card>

        <div className="flex flex-wrap gap-2 rounded-lg border bg-card p-2" data-testid="cost-control-view-tabs">
          <Button variant={activeView === 'inventory' ? 'default' : 'ghost'} onClick={() => changeView('inventory')} data-testid="cost-view-inventory">{ar ? 'المخزون و Food Cost' : 'Stocks & Food Cost'}</Button>
          <Button variant={activeView === 'daily' ? 'default' : 'ghost'} onClick={() => changeView('daily')} data-testid="cost-view-daily">{ar ? 'لوحة اليوم' : 'Aujourd’hui'}</Button>
          <Button variant={activeView === 'profitability' ? 'default' : 'ghost'} onClick={() => changeView('profitability')} data-testid="cost-view-profitability">{ar ? 'الربحية ونقطة التعادل' : 'Rentabilité & seuil'}</Button>
          <Button variant={activeView === 'operations' ? 'default' : 'ghost'} onClick={() => changeView('operations')} data-testid="cost-view-operations">{ar ? 'التخطيط والمشتريات' : 'Planification & achats'}</Button>
        </div>

        {activeView === 'profitability' ? <ProfitabilityPanel periodType={periodType} anchorDate={anchorDate} /> : activeView === 'operations' ? <OperationsPanel /> : activeView === 'daily' ? <DailyOperationsPanel /> : <>

        {showSettings && settingsForm && (
          <Card data-testid="cost-settings-panel">
            <CardHeader><CardTitle className="flex items-center gap-2"><Settings className="h-5 w-5" />{ar ? 'الحدود ونطاق التتبع' : 'Seuils et périmètre'}</CardTitle></CardHeader>
            <CardContent className="space-y-5">
              <div className="grid grid-cols-2 gap-4 lg:grid-cols-6">
                {[
                  ['gap_warning_pct', ar ? 'تنبيه الفجوة %' : 'Alerte écart %'], ['gap_critical_pct', ar ? 'فجوة حرجة %' : 'Écart critique %'],
                  ['food_cost_target_pct', ar ? 'هدف Food Cost %' : 'Cible Food Cost %'], ['waste_target_pct', ar ? 'هدف الهالك %' : 'Cible pertes %'],
                  ['daily_random_min', ar ? 'أدنى العشوائي' : 'Minimum aléatoire'], ['daily_random_max', ar ? 'أقصى العشوائي' : 'Maximum aléatoire'],
                ].map(([key, label]) => <div key={key}><Label>{label}</Label><Input type="number" step="any" min="0" value={settingsForm[key]} onChange={event => setSettingsForm({ ...settingsForm, [key]: event.target.value })} className="mt-1" /></div>)}
              </div>
              <div>
                <Label>{ar ? 'العائلات المتتبعة (اتركها فارغة لمكونات الوصفات)' : 'Familles suivies (vide = ingrédients des recettes)'}</Label>
                <div className="mt-2 flex max-h-32 flex-wrap gap-2 overflow-y-auto rounded-lg border p-3">
                  {families.map(family => {
                    const checked = (settingsForm.tracked_family_ids || []).includes(family.id);
                    return <Button key={family.id} type="button" size="sm" variant={checked ? 'default' : 'outline'} onClick={() => setSettingsForm({ ...settingsForm, tracked_family_ids: checked ? settingsForm.tracked_family_ids.filter(id => id !== family.id) : [...(settingsForm.tracked_family_ids || []), family.id] })}>{ar ? family.name_ar : (family.name_en || family.name)}</Button>;
                  })}
                </div>
              </div>
              <Button onClick={saveSettings} disabled={savingSettings} className="gap-2" data-testid="save-cost-settings-btn"><Save className="h-4 w-4" />{ar ? 'حفظ الإعدادات' : 'Enregistrer'}</Button>
            </CardContent>
          </Card>
        )}

        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          {plan && ['daily', 'weekly', 'monthly'].map(type => <Card key={type}><CardContent className="flex items-center justify-between p-4"><div><p className="text-sm text-muted-foreground">{ar ? `جرد ${periodLabel(type)}` : `Inventaire ${periodLabel(type)}`}</p><p className="mt-1 font-semibold">{plan.periods[type].completed ? (ar ? 'مكتمل لهذه الفترة' : 'Terminé') : (ar ? 'مطلوب لهذه الفترة' : 'À effectuer')}</p></div>{plan.periods[type].completed ? <CheckCircle2 className="h-6 w-6 text-emerald-600" /> : <ClipboardList className="h-6 w-6 text-amber-600" />}</CardContent></Card>)}
        </div>

        {report ? (
          <>
            <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-4" data-testid="cost-report-status">
              <Badge className={statusClass}>{statusLabel(report.status)}</Badge>
              <span className="text-sm font-medium">{periodLabel(report.period_type)} · {report.anchor_date}</span>
              <span className="text-xs text-muted-foreground">{ar ? 'نافذة القياس' : 'Fenêtre mesurée'}: {dateTime(report.effective_start)} ← {dateTime(report.effective_end)}</span>
              <span className="ms-auto font-mono text-xs text-muted-foreground">SHA-256 {report.input_hash?.slice(0, 12)}… · v{report.version}</span>
            </div>

            {report.status === 'incomplete' && <div className="flex gap-3 rounded-lg border border-amber-200 bg-amber-50 p-4 text-amber-900" data-testid="cost-incomplete-explanation"><ShieldAlert className="mt-0.5 h-5 w-5 shrink-0" /><p className="text-sm">{ar ? 'لا توجد لقطتا افتتاح وإغلاق تغطيان كل العناصر. لم يُحتسب استهلاك فعلي أو Food Cost من الرصيد الحالي؛ أنشئ جردًا ثم أعد التقرير.' : 'Les bornes d’inventaire sont insuffisantes. Aucun coût réel n’est inventé à partir du stock courant.'}</p></div>}

            <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
              <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">Food Cost</p><p className="mt-2 text-2xl font-bold" data-testid="food-cost-percentage">{food?.percentage == null ? '—' : `${number(food.percentage)}%`}</p><p className="text-xs text-muted-foreground">{ar ? 'الهدف' : 'Cible'} {number(settings?.food_cost_target_pct)}%</p></CardContent></Card>
              <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'التكلفة الفعلية' : 'Coût réel'}</p><p className="mt-2 text-2xl font-bold">{food?.actual_cost == null ? '—' : number(food.actual_cost)}</p><p className="text-xs text-muted-foreground">{ar ? 'دج' : 'DZD'}</p></CardContent></Card>
              <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'صافي المبيعات' : 'Ventes nettes'}</p><p className="mt-2 text-2xl font-bold">{number(food?.sales_total)}</p><p className="text-xs text-muted-foreground">{ar ? 'دج' : 'DZD'}</p></CardContent></Card>
              <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'الهالك المسجل' : 'Pertes enregistrées'}</p><p className="mt-2 text-2xl font-bold" data-testid="usage-waste-value">{number(report.waste?.value)}</p><p className="text-xs text-muted-foreground">{report.waste?.percentage == null ? '—' : `${number(report.waste.percentage)}%`} · {report.waste?.entry_count || 0} {ar ? 'سجل' : 'entrées'}</p></CardContent></Card>
              <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'تنبيهات الفجوة' : 'Alertes d’écart'}</p><p className="mt-2 text-2xl font-bold text-amber-700">{report.summary.warning_count + report.summary.critical_count}</p><p className="text-xs text-muted-foreground">{report.summary.critical_count} {ar ? 'حرج' : 'critiques'}</p></CardContent></Card>
              <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'أسعار شراء صفرية' : 'Prix d’achat nuls'}</p><p className="mt-2 text-2xl font-bold text-red-700">{quality.count}</p><p className="text-xs text-muted-foreground">{ar ? 'تحتاج مراجعة' : 'À vérifier'}</p></CardContent></Card>
            </div>

            <Card>
              <CardHeader><CardTitle className="flex items-center gap-2"><Calculator className="h-5 w-5" />{ar ? 'معادلة Food Cost' : 'Formule Food Cost'}</CardTitle></CardHeader>
              <CardContent className="text-sm">
                <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                  {[['opening_value', ar ? 'قيمة الافتتاح' : 'Stock initial'], ['purchases_value', ar ? 'مشتريات مؤكدة' : 'Achats confirmés'], ['closing_value', ar ? 'قيمة الإغلاق' : 'Stock final'], ['actual_cost', ar ? 'الاستهلاك الفعلي' : 'Consommation réelle']].map(([key, label]) => <div key={key} className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 font-mono font-semibold">{food?.[key] == null ? '—' : number(food[key])}</p></div>)}
                </div>
                <p className="mt-3 text-center text-xs text-muted-foreground" dir="ltr">(opening + confirmed purchases − closing) ÷ net sales × 100</p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader><CardTitle className="flex items-center gap-2"><BarChart3 className="h-5 w-5" />{ar ? 'فروقات الاستهلاك وتصنيف السبب' : 'Écarts de consommation & causes'}</CardTitle></CardHeader>
              <CardContent className="p-0">
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[1320px] text-sm">
                    <thead className="bg-muted/50 text-xs"><tr>{[
                      ar ? 'المكوّن' : 'Composant', ar ? 'افتتاح' : 'Initial', ar ? 'مشتريات' : 'Achats', ar ? 'إغلاق' : 'Final',
                      ar ? 'نظري' : 'Théorique', ar ? 'فعلي' : 'Réel', ar ? 'الفجوة' : 'Écart', '%',
                      ar ? 'هالك مفسر' : 'Perte expliquée', ar ? 'فجوة غير مفسرة' : 'Écart non expliqué',
                      ar ? 'السبب' : 'Cause', ar ? 'ملاحظة' : 'Note', '',
                    ].map((label, index) => <th key={index} className="p-3 text-start font-medium">{label}</th>)}</tr></thead>
                    <tbody>
                      {(report.rows || []).map(row => {
                        const key = `${report.id}:${row.product_id}`;
                        return <tr key={row.product_id} className={`border-t ${row.alert_level === 'critical' ? 'bg-red-50/60' : row.alert_level === 'warning' ? 'bg-amber-50/50' : ''}`} data-testid={`cost-row-${row.product_id}`}>
                          <td className="p-3"><p className="font-medium">{row.product_name}</p><p className="text-xs text-muted-foreground">{row.unit_of_measure}</p>{row.data_flags?.length > 0 && <p className="mt-1 text-[10px] text-amber-700">{row.data_flags.join(' · ')}</p>}</td>
                          {[row.opening_qty, row.confirmed_purchases_qty, row.closing_qty, row.theoretical_qty, row.actual_qty].map((value, index) => <td key={index} className="p-3 font-mono">{value == null ? '—' : number(value, 4)}</td>)}
                          <td className="p-3 font-mono">{row.gap_qty == null ? '—' : number(row.gap_qty, 4)}</td>
                          <td className="p-3"><Badge variant={row.alert_level === 'critical' ? 'destructive' : 'outline'}>{row.gap_pct == null ? '—' : `${number(row.gap_pct)}%`}</Badge></td>
                          <td className="p-3 font-mono" data-testid={`cost-waste-${row.product_id}`}>{number(row.waste_qty, 4)}<p className="text-xs text-muted-foreground">{number(row.waste_value)} {ar ? 'دج' : 'DZD'}</p></td>
                          <td className="p-3 font-mono" data-testid={`cost-unexplained-${row.product_id}`}>{row.unexplained_gap_qty == null ? '—' : number(row.unexplained_gap_qty, 4)}</td>
                          <td className="p-3"><Select value={row.gap_reason || 'unclassified'} onValueChange={reason => classify(row, reason)} disabled={classifying === key}><SelectTrigger className="w-40"><SelectValue /></SelectTrigger><SelectContent>{REASONS.map(reason => <SelectItem key={reason} value={reason}>{(ar ? REASON_AR : REASON_FR)[reason]}</SelectItem>)}</SelectContent></Select></td>
                          <td className="p-3"><Input value={notes[row.product_id] ?? ''} onChange={event => setNotes({ ...notes, [row.product_id]: event.target.value })} placeholder={ar ? 'تفاصيل السبب' : 'Détails'} className="w-48" /></td>
                          <td className="p-3"><Button size="icon" variant="ghost" onClick={() => classify(row, row.gap_reason || 'other')} disabled={classifying === key} title={ar ? 'حفظ الملاحظة' : 'Enregistrer'}><Save className="h-4 w-4" /></Button></td>
                        </tr>;
                      })}
                    </tbody>
                  </table>
                  {!report.rows?.length && <p className="p-10 text-center text-muted-foreground">{ar ? 'لا توجد مكونات ضمن نطاق التقرير.' : 'Aucun composant dans le périmètre.'}</p>}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader><CardTitle className="flex items-center gap-2"><Database className="h-5 w-5" />{ar ? 'جودة أسعار الشراء' : 'Qualité des prix d’achat'}</CardTitle></CardHeader>
              <CardContent>
                {quality.count === 0 ? <p className="flex items-center gap-2 text-emerald-700"><CheckCircle2 className="h-5 w-5" />{ar ? 'كل المكونات المتتبعة لها سعر شراء موجب.' : 'Tous les prix suivis sont renseignés.'}</p> : <div className="grid gap-2 md:grid-cols-2">{quality.items.map(item => <div key={item.product_id} className="flex items-center justify-between rounded-lg border border-red-100 bg-red-50/50 p-3" data-testid={`zero-price-${item.product_id}`}><div><p className="font-medium">{item.product_name}</p><p className="text-xs text-muted-foreground">{item.cost_source === 'recipe_fallback' ? (ar ? `تُستخدم تكلفة الوصفة احتياطيًا: ${number(item.recipe_fallback_cost)} دج` : `Coût recette de secours: ${number(item.recipe_fallback_cost)} DZD`) : (ar ? 'لا يوجد سعر فعال' : 'Aucun coût effectif')}</p></div><AlertTriangle className="h-5 w-5 text-red-600" /></div>)}</div>}
              </CardContent>
            </Card>
          </>
        ) : (
          <Card><CardContent className="py-16 text-center"><BarChart3 className="mx-auto mb-4 h-12 w-12 text-muted-foreground" /><h2 className="text-xl font-semibold">{ar ? 'لا يوجد تقرير لهذه الفترة' : 'Aucun rapport pour cette période'}</h2><p className="mt-2 text-muted-foreground">{ar ? 'ابدأ بجرد، ثم أنشئ التقرير. دون لقطات ستظهر الحالة غير مكتملة بوضوح.' : 'Effectuez un inventaire puis générez le rapport.'}</p></CardContent></Card>
        )}

        <Card>
          <CardHeader><CardTitle>{ar ? 'التقارير المحفوظة' : 'Rapports enregistrés'}</CardTitle></CardHeader>
          <CardContent className="flex flex-wrap gap-2">{reports.map(item => <Button key={item.id} variant={report?.id === item.id ? 'default' : 'outline'} size="sm" onClick={() => loadReport(item.id)}>{item.anchor_date} · {statusLabel(item.status)} · v{item.version}</Button>)}</CardContent>
        </Card>
        </>}
      </div>
    </PageWrapper>
  );
}
