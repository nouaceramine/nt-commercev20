import { useCallback, useEffect, useState } from 'react';
import { toast } from 'sonner';
import {
  AlertTriangle, Calculator, CheckCircle2, Pencil, Plus, RefreshCw,
  Save, Trash2, TrendingUp, Users, WalletCards,
} from 'lucide-react';
import apiClient from '../lib/apiClient';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { LoadingState } from '../components/LoadingState';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Badge } from '../components/ui/badge';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../components/ui/select';

const emptyCost = (date) => ({
  name: '', name_ar: '', category: 'other', amount: '', frequency: 'monthly',
  start_date: date, end_date: '', notes: '',
});

export default function ProfitabilityPanel({ periodType, anchorDate }) {
  const { language } = useLanguage();
  const ar = language === 'ar';
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [report, setReport] = useState(null);
  const [reports, setReports] = useState([]);
  const [fixedCosts, setFixedCosts] = useState([]);
  const [settings, setSettings] = useState(null);
  const [costForm, setCostForm] = useState(emptyCost(anchorDate));
  const [editingId, setEditingId] = useState('');
  const [showCostForm, setShowCostForm] = useState(false);
  const [saving, setSaving] = useState(false);

  const number = (value, digits = 2) => Number(value ?? 0).toLocaleString(ar ? 'ar-DZ' : 'fr-FR', { maximumFractionDigits: digits });
  const nullable = (value, suffix = '') => value == null ? '—' : `${number(value)}${suffix}`;
  const periodLabel = (type) => ({ daily: ar ? 'يومي' : 'Quotidien', weekly: ar ? 'أسبوعي' : 'Hebdomadaire', monthly: ar ? 'شهري' : 'Mensuel' }[type]);
  const statusLabel = (status) => ({ measured: ar ? 'مقيس' : 'Mesuré', provisional: ar ? 'مؤقت/جزئي' : 'Provisoire/partiel', incomplete: ar ? 'غير مكتمل' : 'Incomplet' }[status] || status);
  const frequencyLabel = (frequency) => ({
    daily: ar ? 'يومي' : 'Par jour', weekly: ar ? 'أسبوعي' : 'Par semaine',
    monthly: ar ? 'شهري' : 'Par mois', yearly: ar ? 'سنوي' : 'Par an',
  }[frequency] || frequency);

  const loadReport = useCallback(async (id) => {
    if (!id) { setReport(null); return; }
    const response = await apiClient.get(`/cost-control/profitability/reports/${id}`);
    setReport(response.data);
  }, []);

  const load = useCallback(async (selectedPeriod = periodType) => {
    setLoading(true);
    try {
      const [reportsRes, costsRes, settingsRes] = await Promise.all([
        apiClient.get(`/cost-control/profitability/reports?period_type=${selectedPeriod}&limit=30`),
        apiClient.get('/cost-control/fixed-costs'),
        apiClient.get('/cost-control/profitability/settings'),
      ]);
      setReports(reportsRes.data || []);
      setFixedCosts(costsRes.data || []);
      setSettings(settingsRes.data);
      await loadReport(reportsRes.data?.[0]?.id);
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setLoading(false);
    }
  }, [loadReport, periodType]);

  useEffect(() => { load(periodType); }, [periodType]); // eslint-disable-line react-hooks/exhaustive-deps

  const generate = async () => {
    setGenerating(true);
    try {
      const response = await apiClient.post('/cost-control/profitability/reports/generate', { period_type: periodType, anchor_date: anchorDate });
      setReport(response.data);
      const list = await apiClient.get(`/cost-control/profitability/reports?period_type=${periodType}&limit=30`);
      setReports(list.data || []);
      toast.success(ar ? 'تم حفظ تقرير الربحية ومصادره' : 'Rapport de rentabilité enregistré');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setGenerating(false);
    }
  };

  const saveSettings = async () => {
    setSaving(true);
    try {
      const response = await apiClient.put('/cost-control/profitability/settings', {
        labor_cost_mode: settings.labor_cost_mode,
        manual_monthly_labor_cost: Number(settings.manual_monthly_labor_cost || 0),
      });
      setSettings(response.data);
      toast.success(ar ? 'تم حفظ أساس تكلفة العمالة' : 'Base du coût de main-d’œuvre enregistrée');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setSaving(false);
    }
  };

  const submitCost = async (event) => {
    event.preventDefault();
    setSaving(true);
    try {
      const payload = {
        ...costForm, amount: Number(costForm.amount), end_date: costForm.end_date || null,
      };
      const response = editingId
        ? await apiClient.put(`/cost-control/fixed-costs/${editingId}`, payload)
        : await apiClient.post('/cost-control/fixed-costs', payload);
      if (editingId) {
        setFixedCosts(previous => previous.map(item => item.id === editingId ? response.data : item));
      } else {
        setFixedCosts(previous => [...previous, response.data]);
      }
      setCostForm(emptyCost(anchorDate));
      setEditingId('');
      setShowCostForm(false);
      toast.success(ar ? 'تم حفظ التكلفة الثابتة دون حركة صندوق' : 'Coût fixe enregistré sans mouvement de caisse');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setSaving(false);
    }
  };

  const editCost = (entry) => {
    setEditingId(entry.id);
    setCostForm({
      name: entry.name || '', name_ar: entry.name_ar || '', category: entry.category || 'other',
      amount: String(entry.amount), frequency: entry.frequency, start_date: entry.start_date,
      end_date: entry.end_date || '', notes: entry.notes || '',
    });
    setShowCostForm(true);
  };

  const deactivateCost = async (entry) => {
    if (!window.confirm(ar ? `تعطيل «${entry.name_ar}»؟ تبقى التقارير السابقة محفوظة.` : `Désactiver « ${entry.name} » ? Les rapports précédents sont conservés.`)) return;
    try {
      await apiClient.delete(`/cost-control/fixed-costs/${entry.id}`);
      setFixedCosts(previous => previous.filter(item => item.id !== entry.id));
      toast.success(ar ? 'عُطّلت التكلفة مع بقاء سجلها' : 'Coût désactivé, historique conservé');
    } catch (error) {
      toast.error(errText(error));
    }
  };

  if (loading) return <LoadingState minHeight="40vh" />;
  const contribution = report?.contribution;
  const accrued = report?.break_even?.accrued;
  const full = report?.break_even?.full_period;

  return (
    <div className="space-y-6" data-testid="profitability-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xl font-bold">{ar ? 'الربحية ونقطة التعادل' : 'Rentabilité & seuil de rentabilité'}</h2>
          <p className="text-sm text-muted-foreground">{ar ? 'هامش المساهمة من لقطة تكلفة البيع، والتكاليف الثابتة والعمالة الموزعة زمنيًا.' : 'Marge sur coût variable depuis les snapshots de vente, coûts fixes et main-d’œuvre au prorata.'}</p>
        </div>
        <Button onClick={generate} disabled={generating} className="gap-2" data-testid="generate-profitability-btn"><RefreshCw className={`h-4 w-4 ${generating ? 'animate-spin' : ''}`} />{ar ? 'إنشاء تقرير الربحية' : 'Générer la rentabilité'}</Button>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><WalletCards className="h-5 w-5" />{ar ? 'التكاليف الثابتة' : 'Coûts fixes'}</CardTitle></CardHeader>
          <CardContent className="space-y-4">
            <p className="text-xs text-muted-foreground">{ar ? 'قواعد تحليلية للتوزيع الزمني فقط؛ لا تُنشئ مصروفًا أو حركة صندوق.' : 'Règles analytiques au prorata uniquement ; aucune dépense ni caisse créée.'}</p>
            <Button variant="outline" className="gap-2" onClick={() => { setEditingId(''); setCostForm(emptyCost(anchorDate)); setShowCostForm(!showCostForm); }} data-testid="toggle-fixed-cost-form"><Plus className="h-4 w-4" />{ar ? 'إضافة تكلفة' : 'Ajouter un coût'}</Button>
            {showCostForm && <form onSubmit={submitCost} className="grid gap-3 rounded-lg border p-4 md:grid-cols-2" data-testid="fixed-cost-form">
              <div><Label>{ar ? 'الاسم الفرنسي' : 'Nom français'}</Label><Input required maxLength={200} value={costForm.name} onChange={event => setCostForm({ ...costForm, name: event.target.value })} className="mt-1" data-testid="fixed-cost-name" /></div>
              <div><Label>{ar ? 'الاسم العربي' : 'Nom arabe'}</Label><Input required maxLength={200} value={costForm.name_ar} onChange={event => setCostForm({ ...costForm, name_ar: event.target.value })} className="mt-1" data-testid="fixed-cost-name-ar" /></div>
              <div><Label>{ar ? 'الفئة' : 'Catégorie'}</Label><Input required maxLength={80} value={costForm.category} onChange={event => setCostForm({ ...costForm, category: event.target.value })} className="mt-1" /></div>
              <div><Label>{ar ? 'المبلغ دج' : 'Montant DZD'}</Label><Input required type="number" min="0.01" step="any" value={costForm.amount} onChange={event => setCostForm({ ...costForm, amount: event.target.value })} className="mt-1" data-testid="fixed-cost-amount" /></div>
              <div><Label>{ar ? 'التكرار' : 'Fréquence'}</Label><Select value={costForm.frequency} onValueChange={frequency => setCostForm({ ...costForm, frequency })}><SelectTrigger className="mt-1"><SelectValue /></SelectTrigger><SelectContent>{['daily', 'weekly', 'monthly', 'yearly'].map(value => <SelectItem key={value} value={value}>{frequencyLabel(value)}</SelectItem>)}</SelectContent></Select></div>
              <div><Label>{ar ? 'تاريخ البداية' : 'Date de début'}</Label><Input required type="date" value={costForm.start_date} onChange={event => setCostForm({ ...costForm, start_date: event.target.value })} className="mt-1" /></div>
              <div><Label>{ar ? 'تاريخ النهاية (اختياري)' : 'Date de fin (optionnel)'}</Label><Input type="date" value={costForm.end_date} onChange={event => setCostForm({ ...costForm, end_date: event.target.value })} className="mt-1" /></div>
              <div><Label>{ar ? 'ملاحظة' : 'Note'}</Label><Input maxLength={2000} value={costForm.notes} onChange={event => setCostForm({ ...costForm, notes: event.target.value })} className="mt-1" /></div>
              <div className="flex gap-2 md:col-span-2"><Button type="submit" disabled={saving} className="gap-2" data-testid="save-fixed-cost-btn"><Save className="h-4 w-4" />{editingId ? (ar ? 'حفظ التعديل' : 'Enregistrer') : (ar ? 'إضافة' : 'Ajouter')}</Button><Button type="button" variant="ghost" onClick={() => { setShowCostForm(false); setEditingId(''); }}>{ar ? 'إلغاء' : 'Annuler'}</Button></div>
            </form>}
            <div className="divide-y rounded-lg border">
              {fixedCosts.map(entry => <div key={entry.id} className="flex flex-wrap items-center gap-3 p-3" data-testid={`fixed-cost-${entry.id}`}><div className="min-w-40 flex-1"><p className="font-medium">{ar ? entry.name_ar : entry.name}</p><p className="text-xs text-muted-foreground">{entry.category} · {frequencyLabel(entry.frequency)} · v{entry.version}</p></div><p className="font-mono font-semibold">{number(entry.amount)} {ar ? 'دج' : 'DZD'}</p><Button size="icon" variant="ghost" onClick={() => editCost(entry)} title={ar ? 'تعديل' : 'Modifier'}><Pencil className="h-4 w-4" /></Button><Button size="icon" variant="ghost" onClick={() => deactivateCost(entry)} title={ar ? 'تعطيل' : 'Désactiver'} data-testid={`deactivate-fixed-cost-${entry.id}`}><Trash2 className="h-4 w-4" /></Button></div>)}
              {!fixedCosts.length && <p className="p-5 text-center text-sm text-muted-foreground">{ar ? 'لم تُدخل تكاليف ثابتة بعد.' : 'Aucun coût fixe saisi.'}</p>}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Users className="h-5 w-5" />{ar ? 'أساس تكلفة العمالة' : 'Base du coût de main-d’œuvre'}</CardTitle></CardHeader>
          <CardContent className="space-y-4">
            {settings && <>
              <Label>{ar ? 'طريقة الحساب' : 'Méthode'}</Label>
              <Select value={settings.labor_cost_mode} onValueChange={labor_cost_mode => setSettings({ ...settings, labor_cost_mode })}><SelectTrigger data-testid="labor-cost-mode"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="employee_salaries">{ar ? 'الرواتب الأساسية للموظفين' : 'Salaires de base des employés'}</SelectItem><SelectItem value="workers_payroll">{ar ? 'برنامج العمال والحضور (أجور الفترات) — مرتبط بالنظام' : 'Programme ouvriers lié'}</SelectItem><SelectItem value="manual_monthly">{ar ? 'مبلغ شهري يدوي' : 'Montant mensuel manuel'}</SelectItem><SelectItem value="excluded">{ar ? 'استبعاد العمالة' : 'Exclure la main-d’œuvre'}</SelectItem></SelectContent></Select>
              {settings.labor_cost_mode === 'manual_monthly' && <div><Label>{ar ? 'تكلفة العمالة الشهرية دج' : 'Coût mensuel DZD'}</Label><Input type="number" min="0" step="any" value={settings.manual_monthly_labor_cost} onChange={event => setSettings({ ...settings, manual_monthly_labor_cost: event.target.value })} className="mt-1" data-testid="manual-labor-cost" /></div>}
              <p className="text-xs text-muted-foreground">{ar ? 'اختيار «برنامج العمال» يقرأ أجور فترات العمال من جدول العمال. السلف وخيارات الدفع النقدية لا تُضاف كتكلفة جديدة؛ وإن لم توجد رواتب في جدول الموظفين يُستخدم جدول العمال تلقائيًا.' : 'Les salaires de base sont proratisés ; commissions et avances ne sont pas ajoutées.'}</p>
              <Button onClick={saveSettings} disabled={saving} variant="outline" className="gap-2" data-testid="save-profitability-settings"><Save className="h-4 w-4" />{ar ? 'حفظ أساس العمالة' : 'Enregistrer la base'}</Button>
            </>}
          </CardContent>
        </Card>
      </div>

      {report ? <>
        <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-4" data-testid="profitability-status">
          <Badge>{statusLabel(report.status)}</Badge><span className="text-sm font-medium">{periodLabel(report.period_type)} · {report.anchor_date}</span><span className="text-xs text-muted-foreground">{ar ? 'محسوب حتى' : 'Calculé jusqu’au'}: {new Date(report.analysis_end).toLocaleString(ar ? 'ar-DZ' : 'fr-FR')}</span><span className="ms-auto font-mono text-xs text-muted-foreground">SHA-256 {report.input_hash?.slice(0, 12)}… · v{report.version}</span>
        </div>
        {report.is_open && <div className="flex gap-3 rounded-lg border border-amber-200 bg-amber-50 p-4 text-amber-900"><AlertTriangle className="h-5 w-5 shrink-0" /><p className="text-sm">{ar ? 'الفترة ما زالت مفتوحة: النتيجة والتعادل «المستحق» حتى لحظة الحساب، بينما هدف الفترة الكاملة يظهر منفصلًا.' : 'Période ouverte : le seuil couru est calculé à date et la cible pleine est affichée séparément.'}</p></div>}

        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'صافي مبيعات الأطباق' : 'Ventes nettes des plats'}</p><p className="mt-2 text-2xl font-bold">{number(report.sales.dish_net_revenue)}</p><p className="text-xs text-muted-foreground">{ar ? 'دج' : 'DZD'}</p></CardContent></Card>
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'التكلفة المتغيرة' : 'Coût variable'}</p><p className="mt-2 text-2xl font-bold">{number(contribution.variable_cost)}</p><p className="text-xs text-muted-foreground">{ar ? 'من لقطات البيع' : 'Snapshots de vente'}</p></CardContent></Card>
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'هامش المساهمة' : 'Marge sur coût variable'}</p><p className="mt-2 text-2xl font-bold" data-testid="contribution-margin">{number(contribution.contribution_margin)}</p><p className="text-xs text-muted-foreground">{nullable(contribution.margin_pct, '%')}</p></CardContent></Card>
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'النتيجة بعد الثابت والعمالة' : 'Résultat après fixes & main-d’œuvre'}</p><p className={`mt-2 text-2xl font-bold ${report.operating_profit_after_fixed_labor < 0 ? 'text-red-700' : 'text-emerald-700'}`} data-testid="operating-profit">{number(report.operating_profit_after_fixed_labor)}</p><p className="text-xs text-muted-foreground">{ar ? 'تقدير تحليلي دج' : 'Estimation analytique DZD'}</p></CardContent></Card>
        </div>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><TrendingUp className="h-5 w-5" />{ar ? 'نقطة التعادل' : 'Seuil de rentabilité'}</CardTitle></CardHeader>
          <CardContent className="grid gap-4 md:grid-cols-2">
            {[[accrued, ar ? 'المستحق حتى لحظة الحساب' : 'Couru à date'], [full, ar ? 'هدف الفترة الكاملة' : 'Cible de la période complète']].map(([target, label], index) => <div key={label} className="rounded-lg bg-muted/50 p-4" data-testid={index === 0 ? 'break-even-accrued' : 'break-even-full'}><p className="text-sm font-medium">{label}</p><p className="mt-2 text-3xl font-bold" data-testid={index === 0 ? 'break-even-revenue' : undefined}>{nullable(target.revenue)}</p><p className="text-xs text-muted-foreground">{ar ? 'دج مبيعات أطباق' : 'DZD de ventes de plats'}</p><div className="mt-3 grid grid-cols-2 gap-2 text-xs"><span>{ar ? 'ثابت + عمالة' : 'Fixes + main-d’œuvre'}: <b>{number(target.fixed_and_labor)}</b></span><span>{ar ? 'المتبقي' : 'Restant'}: <b>{nullable(target.remaining_revenue)}</b></span><span>{ar ? 'التقدم' : 'Progression'}: <b>{nullable(target.progress_pct, '%')}</b></span><span>{ar ? 'الحالة' : 'Statut'}: <b>{target.status}</b></span></div></div>)}
            <p className="text-xs text-muted-foreground md:col-span-2" dir="ltr">Break-even revenue = (fixed costs + base labor) ÷ contribution margin ratio</p>
          </CardContent>
        </Card>

        <div className="grid gap-3 md:grid-cols-4">
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'ثابت مستحق' : 'Fixes courus'}</p><p className="mt-1 text-xl font-bold">{number(report.fixed_costs.accrued.total)}</p></CardContent></Card>
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'عمالة مستحقة' : 'Main-d’œuvre courue'}</p><p className="mt-1 text-xl font-bold">{number(report.labor.accrued.total)}</p></CardContent></Card>
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'ثابت الفترة كاملة' : 'Fixes période pleine'}</p><p className="mt-1 text-xl font-bold">{number(report.fixed_costs.full_period.total)}</p></CardContent></Card>
          <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'عمالة الفترة كاملة' : 'Main-d’œuvre période pleine'}</p><p className="mt-1 text-xl font-bold">{number(report.labor.full_period.total)}</p></CardContent></Card>
        </div>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Calculator className="h-5 w-5" />{ar ? 'هامش المساهمة لكل طبق' : 'Marge par plat'}</CardTitle></CardHeader>
          <CardContent className="p-0"><div className="overflow-x-auto"><table className="w-full min-w-[900px] text-sm"><thead className="bg-muted/50 text-xs"><tr>{[ar ? 'الطبق' : 'Plat', ar ? 'الكمية الصافية' : 'Qté nette', ar ? 'متوسط البيع' : 'Prix moyen', ar ? 'متوسط التكلفة' : 'Coût moyen', ar ? 'صافي الإيراد' : 'Revenu net', ar ? 'التكلفة المتغيرة' : 'Coût variable', ar ? 'هامش المساهمة' : 'Marge', '%'].map(label => <th key={label} className="p-3 text-start font-medium">{label}</th>)}</tr></thead><tbody>{report.dishes.map(row => <tr key={row.product_id} className="border-t" data-testid={`dish-row-${row.product_id}`}><td className="p-3"><p className="font-medium">{ar ? row.name_ar : row.name}</p>{row.data_flags?.length > 0 && <p className="text-xs text-amber-700">{row.data_flags.join(' · ')}</p>}</td><td className="p-3 font-mono">{number(row.quantity, 4)}</td><td className="p-3 font-mono">{nullable(row.average_selling_price)}</td><td className="p-3 font-mono">{nullable(row.average_variable_cost)}</td><td className="p-3 font-mono">{number(row.net_revenue)}</td><td className="p-3 font-mono">{number(row.variable_cost)}</td><td className={`p-3 font-mono font-semibold ${row.contribution_margin < 0 ? 'text-red-700' : ''}`}>{number(row.contribution_margin)}</td><td className="p-3">{nullable(row.margin_pct, '%')}</td></tr>)}</tbody></table>{!report.dishes.length && <p className="p-10 text-center text-muted-foreground">{ar ? 'لا مبيعات أطباق في الفترة.' : 'Aucune vente de plats sur la période.'}</p>}</div></CardContent>
        </Card>

        {report.data_flags?.length > 0 && <div className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900"><p className="font-medium">{ar ? 'ملاحظات جودة الحساب' : 'Notes de qualité'}</p><p className="mt-1 font-mono text-xs">{report.data_flags.join(' · ')}</p></div>}
      </> : <Card><CardContent className="py-14 text-center"><TrendingUp className="mx-auto mb-4 h-12 w-12 text-muted-foreground" /><h3 className="text-lg font-semibold">{ar ? 'لا يوجد تقرير ربحية لهذه الفترة' : 'Aucun rapport de rentabilité'}</h3><p className="mt-2 text-sm text-muted-foreground">{ar ? 'أدخل التكاليف الثابتة ثم أنشئ التقرير.' : 'Saisissez les coûts fixes puis générez le rapport.'}</p></CardContent></Card>}

      <Card><CardHeader><CardTitle>{ar ? 'تقارير الربحية المحفوظة' : 'Rapports de rentabilité enregistrés'}</CardTitle></CardHeader><CardContent className="flex flex-wrap gap-2">{reports.map(item => <Button key={item.id} variant={report?.id === item.id ? 'default' : 'outline'} size="sm" onClick={() => loadReport(item.id)}>{item.anchor_date} · {statusLabel(item.status)} · v{item.version}</Button>)}</CardContent></Card>
      <div className="flex items-start gap-2 text-xs text-muted-foreground"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" /><p>{ar ? 'النتيجة التشغيلية هنا تقدير بعد التكاليف الثابتة والرواتب الأساسية، وليست بديلًا عن قائمة الدخل المحاسبية؛ المصاريف المتغيرة غير المرتبطة بالأطباق لا تدخل في هامش المساهمة.' : 'Le résultat est une estimation après coûts fixes et salaires de base, pas un compte de résultat comptable complet.'}</p></div>
    </div>
  );
}
