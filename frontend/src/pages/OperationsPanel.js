import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import {
  AlertTriangle, CalendarDays, CheckCircle2, CloudRain, PackageOpen,
  RefreshCw, Save, Settings, ShoppingCart, Trash2, Users, WalletCards,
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

const localDate = (offset = 0) => {
  const value = new Date();
  value.setDate(value.getDate() + offset);
  return value.toISOString().slice(0, 10);
};

export default function OperationsPanel() {
  const { language } = useLanguage();
  const ar = language === 'ar';
  const [section, setSection] = useState('purchases');
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState('');
  const [settings, setSettings] = useState(null);
  const [showSettings, setShowSettings] = useState(false);
  const [recommendations, setRecommendations] = useState([]);
  const [recommendation, setRecommendation] = useState(null);
  const [selected, setSelected] = useState([]);
  const [supplierOverrides, setSupplierOverrides] = useState({});
  const [suppliers, setSuppliers] = useState([]);
  const [forecasts, setForecasts] = useState([]);
  const [forecast, setForecast] = useState(null);
  const [forecastStart, setForecastStart] = useState(localDate(1));
  const [forecastDays, setForecastDays] = useState(7);
  const [adjustments, setAdjustments] = useState({});
  const [products, setProducts] = useState([]);
  const [wasteList, setWasteList] = useState([]);
  const [wasteForm, setWasteForm] = useState({ product_id: '', quantity: '1', reason: '' });

  const number = (value, digits = 2) => Number(value ?? 0).toLocaleString(ar ? 'ar-DZ' : 'fr-FR', { maximumFractionDigits: digits });
  const nullable = (value, suffix = '', digits = 2) => value == null ? '—' : `${number(value, digits)}${suffix}`;
  const productName = product => ar ? (product.name_ar || product.name_en || product.name || product.id) : (product.name || product.name_en || product.name_ar || product.id);
  const statusLabel = status => ({
    ready: ar ? 'جاهز' : 'Prêt', incomplete: ar ? 'غير مكتمل' : 'Incomplet', estimated: ar ? 'تقديري' : 'Estimé',
    recommended: ar ? 'مقترح' : 'Recommandé', covered: ar ? 'مغطى' : 'Couvert', no_usage_baseline: ar ? 'لا أساس استهلاك' : 'Sans base',
  }[status] || status);

  const loadRecommendation = useCallback(async id => {
    if (!id) { setRecommendation(null); return; }
    const response = await apiClient.get(`/cost-control/purchase-recommendations/${id}`);
    setRecommendation(response.data);
    setSelected([]);
    setSupplierOverrides({});
  }, []);

  const loadForecast = useCallback(async id => {
    if (!id) { setForecast(null); return; }
    const response = await apiClient.get(`/cost-control/forecasts/${id}`);
    setForecast(response.data);
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [settingsRes, recommendationsRes, forecastsRes, suppliersRes, productsRes, wasteRes] = await Promise.all([
        apiClient.get('/cost-control/operations/settings'),
        apiClient.get('/cost-control/purchase-recommendations?limit=30'),
        apiClient.get('/cost-control/forecasts?limit=30'),
        apiClient.get('/suppliers'),
        apiClient.get('/products'),
        apiClient.get('/production/waste?days=30'),
      ]);
      setSettings(settingsRes.data);
      setRecommendations(recommendationsRes.data || []);
      setForecasts(forecastsRes.data || []);
      setSuppliers(Array.isArray(suppliersRes.data) ? suppliersRes.data : []);
      setProducts(Array.isArray(productsRes.data) ? productsRes.data : (productsRes.data?.products || []));
      setWasteList(Array.isArray(wasteRes.data) ? wasteRes.data : []);
      await Promise.all([
        loadRecommendation(recommendationsRes.data?.[0]?.id),
        loadForecast(forecastsRes.data?.[0]?.id),
      ]);
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setLoading(false);
    }
  }, [loadForecast, loadRecommendation]);

  useEffect(() => { load(); }, [load]);

  const saveSettings = async () => {
    setWorking('settings');
    try {
      const numeric = [
        'purchase_coverage_days', 'purchase_safety_pct', 'price_increase_alert_pct',
        'forecast_lookback_days', 'low_stock_days', 'target_revenue_per_labor_hour',
        'shift_hours', 'min_staff', 'max_staff',
      ].reduce((result, key) => ({ ...result, [key]: Number(settings[key]) }), {});
      const response = await apiClient.put('/cost-control/operations/settings', { ...settings, ...numeric });
      setSettings(response.data);
      setShowSettings(false);
      toast.success(ar ? 'تم حفظ إعدادات التخطيط مع سجل التدقيق' : 'Paramètres de planification enregistrés');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setWorking('');
    }
  };

  const generateRecommendations = async () => {
    setWorking('recommendations');
    try {
      const response = await apiClient.post('/cost-control/purchase-recommendations/generate', {});
      setRecommendation(response.data);
      setSelected([]);
      setSupplierOverrides({});
      const list = await apiClient.get('/cost-control/purchase-recommendations?limit=30');
      setRecommendations(list.data || []);
      toast.success(ar ? 'حُفظت التوصيات ومصادرها؛ لم تُنشأ أي مشتريات' : 'Recommandations enregistrées ; aucun achat créé');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setWorking('');
    }
  };

  const createDrafts = async () => {
    if (!recommendation || !selected.length) return;
    if (!window.confirm(ar
      ? 'إنشاء مسودات شراء خاملة للمكونات المختارة؟ لن يتغير المخزون أو الصندوق أو رصيد المورد قبل التأكيد اليدوي من صفحة المشتريات.'
      : 'Créer des brouillons d’achat inactifs ? Stock, caisse et fournisseurs resteront inchangés avant confirmation manuelle.')) return;
    setWorking('drafts');
    try {
      const response = await apiClient.post(`/cost-control/purchase-recommendations/${recommendation.id}/create-drafts`, {
        row_ids: selected, supplier_overrides: supplierOverrides,
      });
      toast.success(ar
        ? `أُنشئت ${response.data.created_count} مسودة خاملة؛ إعادة المختار السابق: ${response.data.idempotent_replays}`
        : `${response.data.created_count} brouillon(s) créé(s) ; ${response.data.idempotent_replays} ligne(s) déjà convertie(s)`);
      await loadRecommendation(recommendation.id);
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setWorking('');
    }
  };

  const forecastDates = useMemo(() => Array.from({ length: Number(forecastDays) || 1 }, (_, index) => {
    const day = new Date(`${forecastStart}T12:00:00`);
    day.setDate(day.getDate() + index);
    return day.toISOString().slice(0, 10);
  }), [forecastDays, forecastStart]);

  const adjustmentFor = day => adjustments[day] || {
    date: day, weather: 'clear', weather_impact_pct: 0, event_label: '', event_impact_pct: 0,
  };
  const updateAdjustment = (day, changes) => setAdjustments(previous => ({
    ...previous, [day]: { ...adjustmentFor(day), ...changes, date: day },
  }));

  const generateForecast = async () => {
    setWorking('forecast');
    try {
      const response = await apiClient.post('/cost-control/forecasts/generate', {
        start_date: forecastStart, days: Number(forecastDays),
        adjustments: forecastDates.map(day => {
          const item = adjustmentFor(day);
          return {
            ...item,
            weather_impact_pct: Number(item.weather_impact_pct || 0),
            event_impact_pct: Number(item.event_impact_pct || 0),
          };
        }),
      });
      setForecast(response.data);
      const list = await apiClient.get('/cost-control/forecasts?limit=30');
      setForecasts(list.data || []);
      toast.success(ar ? 'حُفظ التنبؤ وجدول العمالة والتدفق التقديري' : 'Prévision, planning suggéré et trésorerie estimée enregistrés');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setWorking('');
    }
  };

  const recordWaste = async () => {
    const product = products.find(item => item.id === wasteForm.product_id);
    if (!product) return;
    if (!window.confirm(ar
      ? `تسجيل هالك «${productName(product)}» بكمية ${wasteForm.quantity}؟ سيُخصم المخزون فورًا عبر مسار الإنتاج الرسمي.`
      : `Enregistrer la perte de ${productName(product)} ? Le stock sera déduit immédiatement.`)) return;
    setWorking('waste');
    try {
      await apiClient.post('/production/waste', {
        product_id: wasteForm.product_id, quantity: Number(wasteForm.quantity), reason: wasteForm.reason.trim(),
      });
      setWasteForm({ product_id: '', quantity: '1', reason: '' });
      const [wasteRes, productsRes] = await Promise.all([
        apiClient.get('/production/waste?days=30'), apiClient.get('/products'),
      ]);
      setWasteList(wasteRes.data || []);
      setProducts(Array.isArray(productsRes.data) ? productsRes.data : (productsRes.data?.products || []));
      toast.success(ar ? 'سُجل الهالك وخُصم المخزون عبر المسار الرسمي' : 'Perte enregistrée et stock déduit');
    } catch (error) {
      toast.error(errText(error));
    } finally {
      setWorking('');
    }
  };

  if (loading) return <LoadingState minHeight="40vh" />;
  const selectableRows = (recommendation?.rows || []).filter(row => row.status === 'recommended' && !row.draft_purchase_id);

  return (
    <div className="space-y-6" data-testid="operations-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xl font-bold">{ar ? 'التخطيط والمشتريات والتنبؤ' : 'Planification, achats & prévisions'}</h2>
          <p className="text-sm text-muted-foreground">{ar ? 'توصيات من الاستهلاك الفعلي، ومسودات خاملة لا تتحرك ماليًا أو مخزونيًا قبل تأكيدها.' : 'Recommandations basées sur l’usage réel et brouillons inactifs avant confirmation.'}</p>
        </div>
        <Button variant="outline" size="icon" onClick={() => setShowSettings(!showSettings)} data-testid="operations-settings-btn"><Settings className="h-4 w-4" /></Button>
      </div>

      <div className="flex flex-wrap gap-2 rounded-lg border bg-card p-2">
        <Button variant={section === 'purchases' ? 'default' : 'ghost'} onClick={() => setSection('purchases')} data-testid="ops-section-purchases"><ShoppingCart className="me-2 h-4 w-4" />{ar ? 'المشتريات المقترحة' : 'Achats suggérés'}</Button>
        <Button variant={section === 'forecast' ? 'default' : 'ghost'} onClick={() => setSection('forecast')} data-testid="ops-section-forecast"><CloudRain className="me-2 h-4 w-4" />{ar ? 'الطلب والعمالة والنقد' : 'Demande, équipe & trésorerie'}</Button>
        <Button variant={section === 'waste' ? 'default' : 'ghost'} onClick={() => setSection('waste')} data-testid="ops-section-waste"><Trash2 className="me-2 h-4 w-4" />{ar ? 'الهالك' : 'Pertes'}</Button>
      </div>

      {showSettings && settings && <Card data-testid="operations-settings-panel">
        <CardHeader><CardTitle>{ar ? 'إعدادات التخطيط والتنبيه' : 'Paramètres de planification et alertes'}</CardTitle></CardHeader>
        <CardContent className="space-y-4">
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
            {[
              ['purchase_coverage_days', ar ? 'أيام تغطية الشراء' : 'Jours de couverture', '1'],
              ['purchase_safety_pct', ar ? 'هامش الأمان %' : 'Marge sécurité %', '0'],
              ['price_increase_alert_pct', ar ? 'تنبيه زيادة السعر %' : 'Alerte hausse prix %', '0'],
              ['forecast_lookback_days', ar ? 'أيام تاريخ التنبؤ' : 'Historique prévision', '7'],
              ['low_stock_days', ar ? 'حد المخزون المنخفض/يوم' : 'Seuil stock bas/jours', '0'],
              ['target_revenue_per_labor_hour', ar ? 'مبيعات مستهدفة/ساعة عمل' : 'Ventes cibles/heure', '0.01'],
              ['shift_hours', ar ? 'ساعات الوردية' : 'Heures par poste', '0.5'],
              ['min_staff', ar ? 'أدنى الموظفين' : 'Équipe minimale', '0'],
              ['max_staff', ar ? 'أقصى الموظفين' : 'Équipe maximale', '1'],
            ].map(([key, label, min]) => <div key={key}><Label>{label}</Label><Input type="number" min={min} step="any" value={settings[key]} onChange={event => setSettings({ ...settings, [key]: event.target.value })} className="mt-1" data-testid={`operations-setting-${key}`} /></div>)}
            <div><Label>{ar ? 'تقرير أساس الشراء' : 'Rapport source achats'}</Label><Select value={settings.usage_report_period} onValueChange={usage_report_period => setSettings({ ...settings, usage_report_period })}><SelectTrigger className="mt-1"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="daily">{ar ? 'يومي' : 'Quotidien'}</SelectItem><SelectItem value="weekly">{ar ? 'أسبوعي' : 'Hebdomadaire'}</SelectItem><SelectItem value="monthly">{ar ? 'شهري' : 'Mensuel'}</SelectItem></SelectContent></Select></div>
          </div>
          <Button onClick={saveSettings} disabled={working === 'settings'} className="gap-2" data-testid="save-operations-settings"><Save className="h-4 w-4" />{ar ? 'حفظ الإعدادات' : 'Enregistrer'}</Button>
        </CardContent>
      </Card>}

      {section === 'purchases' && <>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-muted-foreground" dir="ltr">daily usage = actual usage ÷ measurement days · target = daily usage × coverage × (1 + safety %)</p>
          <Button onClick={generateRecommendations} disabled={working === 'recommendations'} className="gap-2" data-testid="generate-purchase-recommendations"><RefreshCw className={`h-4 w-4 ${working === 'recommendations' ? 'animate-spin' : ''}`} />{ar ? 'توليد توصيات' : 'Générer les recommandations'}</Button>
        </div>
        {recommendation ? <>
          <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-4" data-testid="purchase-recommendation-status">
            <Badge>{statusLabel(recommendation.status)}</Badge>
            <span className="text-sm">{ar ? 'تقرير الاستهلاك المصدر' : 'Rapport de consommation source'}: {recommendation.source_report_id}</span>
            <span className="text-xs text-muted-foreground">{number(recommendation.measurement_days, 4)} {ar ? 'يوم قياس' : 'jours mesurés'}</span>
            <span className="ms-auto font-mono text-xs">SHA-256 {recommendation.input_hash?.slice(0, 12)}…</span>
          </div>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'مكونات مقترحة' : 'Lignes recommandées'}</p><p className="mt-2 text-2xl font-bold">{recommendation.summary.recommended_count}</p></CardContent></Card>
            <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'مغطاة بالمخزون/المسودات' : 'Couvertes'}</p><p className="mt-2 text-2xl font-bold">{recommendation.summary.covered_count}</p></CardContent></Card>
            <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'بدون مورد' : 'Sans fournisseur'}</p><p className="mt-2 text-2xl font-bold text-amber-700">{recommendation.summary.missing_supplier_count}</p></CardContent></Card>
            <Card><CardContent className="p-4"><p className="text-xs text-muted-foreground">{ar ? 'التكلفة التقديرية' : 'Coût estimé'}</p><p className="mt-2 text-2xl font-bold">{number(recommendation.summary.estimated_total)}</p><p className="text-xs text-muted-foreground">{ar ? 'دج' : 'DZD'}</p></CardContent></Card>
          </div>
          <Card>
            <CardHeader><CardTitle className="flex items-center gap-2"><PackageOpen className="h-5 w-5" />{ar ? 'اختيار المكونات وتحويلها الصريح إلى مسودات' : 'Sélection et conversion explicite en brouillons'}</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <Button variant="outline" size="sm" onClick={() => setSelected(selected.length === selectableRows.length ? [] : selectableRows.map(row => row.product_id))} disabled={!selectableRows.length}>{selected.length === selectableRows.length && selectableRows.length ? (ar ? 'إلغاء تحديد الكل' : 'Tout désélectionner') : (ar ? 'تحديد كل المقترح' : 'Tout sélectionner')}</Button>
                <Button onClick={createDrafts} disabled={!selected.length || working === 'drafts'} className="gap-2" data-testid="create-purchase-drafts"><ShoppingCart className="h-4 w-4" />{ar ? `إنشاء مسودات (${selected.length})` : `Créer brouillons (${selected.length})`}</Button>
                <span className="text-xs text-muted-foreground">{ar ? 'لا خصم مخزون ولا التزام مالي هنا.' : 'Aucun mouvement de stock ni effet financier ici.'}</span>
              </div>
              <div className="overflow-x-auto rounded-lg border">
                <table className="w-full min-w-[1400px] text-sm">
                  <thead className="bg-muted/50 text-xs"><tr>{['', ar ? 'المكوّن' : 'Composant', ar ? 'الاستهلاك اليومي' : 'Usage/jour', ar ? 'المخزون' : 'Stock', ar ? 'في مسودات' : 'En brouillons', ar ? 'هدف التغطية' : 'Cible', ar ? 'المقترح' : 'Suggéré', ar ? 'المورد' : 'Fournisseur', ar ? 'سعر الوحدة' : 'Prix unitaire', ar ? 'الإجمالي' : 'Total', ar ? 'الحالة' : 'Statut'].map((label, index) => <th key={index} className="p-3 text-start font-medium">{label}</th>)}</tr></thead>
                  <tbody>{recommendation.rows.map(row => <tr key={row.product_id} className="border-t align-top" data-testid={`recommendation-row-${row.product_id}`}>
                    <td className="p-3"><input type="checkbox" className="h-4 w-4" checked={selected.includes(row.product_id)} disabled={row.status !== 'recommended' || Boolean(row.draft_purchase_id)} onChange={event => setSelected(previous => event.target.checked ? [...previous, row.product_id] : previous.filter(id => id !== row.product_id))} data-testid={`select-recommendation-${row.product_id}`} /></td>
                    <td className="p-3"><p className="font-medium">{ar ? row.name_ar : row.name}</p><p className="text-xs text-muted-foreground">{row.unit_of_measure}</p>{row.data_flags?.length > 0 && <p className="mt-1 text-xs text-amber-700">{row.data_flags.join(' · ')}</p>}{row.price_alerts?.length > 0 && <p className="mt-1 text-xs font-medium text-red-700">{ar ? 'زيادة سعر' : 'Hausse prix'} +{number(row.price_alerts[0].change_percent)}%</p>}</td>
                    <td className="p-3 font-mono">{nullable(row.daily_usage_qty, '', 4)}</td><td className="p-3 font-mono">{number(row.current_stock_qty, 4)}</td><td className="p-3 font-mono">{number(row.on_order_qty, 4)}</td><td className="p-3 font-mono">{nullable(row.coverage_target_qty, '', 4)}</td><td className="p-3 font-mono font-bold">{nullable(row.suggested_qty, '', 4)}</td>
                    <td className="p-3"><Select value={supplierOverrides[row.product_id] || row.supplier_id || ''} onValueChange={value => setSupplierOverrides({ ...supplierOverrides, [row.product_id]: value })} disabled={Boolean(row.draft_purchase_id)}><SelectTrigger className="w-52" data-testid={`supplier-override-${row.product_id}`}><SelectValue placeholder={ar ? 'اختر موردًا' : 'Choisir fournisseur'} /></SelectTrigger><SelectContent>{suppliers.map(supplier => <SelectItem key={supplier.id} value={supplier.id}>{ar ? (supplier.name_ar || supplier.name) : supplier.name}</SelectItem>)}</SelectContent></Select>{row.draft_invoice_number && <Link to="/purchases" className="mt-1 block text-xs text-primary underline">{row.draft_invoice_number}</Link>}</td>
                    <td className="p-3 font-mono">{number(row.estimated_unit_cost)}</td><td className="p-3 font-mono">{number(row.estimated_total)}</td><td className="p-3"><Badge variant={row.status === 'recommended' ? 'default' : 'outline'}>{statusLabel(row.status)}</Badge></td>
                  </tr>)}</tbody>
                </table>
                {!recommendation.rows.length && <p className="p-10 text-center text-muted-foreground">{ar ? 'لا توجد مكونات في المصدر.' : 'Aucune ligne source.'}</p>}
              </div>
            </CardContent>
          </Card>
          {recommendation.price_alerts?.length > 0 && <Card><CardHeader><CardTitle className="flex items-center gap-2"><AlertTriangle className="h-5 w-5 text-amber-600" />{ar ? 'سجل زيادات أسعار الموردين' : 'Historique des hausses fournisseurs'}</CardTitle></CardHeader><CardContent className="grid gap-2 md:grid-cols-2">{recommendation.price_alerts.map((alert, index) => <div key={`${alert.product_id}-${alert.reference}-${index}`} className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm"><p className="font-medium">{alert.product_name}</p><p className="text-xs">{number(alert.old_price)} ← {number(alert.new_price)} {ar ? 'دج' : 'DZD'} · +{number(alert.change_percent)}%</p><p className="text-xs text-muted-foreground">{alert.supplier_name || '—'} · {alert.reference}</p></div>)}</CardContent></Card>}
        </> : <Card><CardContent className="py-14 text-center"><ShoppingCart className="mx-auto mb-4 h-12 w-12 text-muted-foreground" /><p>{ar ? 'أنشئ أولًا تقرير استهلاك مكتملًا ثم ولّد التوصيات.' : 'Générez d’abord un rapport de consommation complet.'}</p></CardContent></Card>}
        <Card><CardHeader><CardTitle>{ar ? 'تقارير التوصيات المحفوظة' : 'Recommandations enregistrées'}</CardTitle></CardHeader><CardContent className="flex flex-wrap gap-2">{recommendations.map(item => <Button key={item.id} size="sm" variant={recommendation?.id === item.id ? 'default' : 'outline'} onClick={() => loadRecommendation(item.id)}>{new Date(item.created_at).toLocaleDateString(ar ? 'ar-DZ' : 'fr-FR')} · {item.summary?.recommended_count ?? 0}</Button>)}</CardContent></Card>
      </>}

      {section === 'forecast' && <>
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><CalendarDays className="h-5 w-5" />{ar ? 'أيام التنبؤ ومعاملات الطقس والأحداث' : 'Jours, météo et événements'}</CardTitle></CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-3 md:grid-cols-3">
              <div><Label>{ar ? 'أول يوم مستقبلي' : 'Premier jour futur'}</Label><Input type="date" min={localDate(1)} value={forecastStart} onChange={event => setForecastStart(event.target.value)} className="mt-1" data-testid="forecast-start-date" /></div>
              <div><Label>{ar ? 'عدد أيام تفاصيل الطلب' : 'Jours de détail demande'}</Label><Input type="number" min="1" max="14" value={forecastDays} onChange={event => setForecastDays(Math.max(1, Math.min(14, Number(event.target.value))))} className="mt-1" data-testid="forecast-days" /></div>
              <div className="flex items-end"><Button onClick={generateForecast} disabled={working === 'forecast'} className="w-full gap-2" data-testid="generate-demand-forecast"><RefreshCw className={`h-4 w-4 ${working === 'forecast' ? 'animate-spin' : ''}`} />{ar ? 'حفظ التنبؤ التقديري' : 'Générer la prévision'}</Button></div>
            </div>
            <p className="text-xs text-muted-foreground">{ar ? 'المعاملات اليدوية مستقلة وتُضرب تراكبيًا. لا يوجد اتصال تلقائي بالطقس، ولا كتابة حضور أو ورديات.' : 'Les ajustements manuels se composent multiplicativement ; aucune API météo ni écriture de présence.'}</p>
            <div className="grid gap-3 lg:grid-cols-2">
              {forecastDates.map(day => {
                const item = adjustmentFor(day);
                return <div key={day} className="grid gap-2 rounded-lg border p-3 md:grid-cols-5" data-testid={`forecast-adjustment-${day}`}>
                  <div className="md:col-span-5"><p className="text-sm font-semibold">{day}</p></div>
                  <div><Label>{ar ? 'الطقس' : 'Météo'}</Label><Select value={item.weather} onValueChange={weather => updateAdjustment(day, { weather })}><SelectTrigger className="mt-1"><SelectValue /></SelectTrigger><SelectContent>{['clear', 'rain', 'cold', 'heat', 'other'].map(value => <SelectItem key={value} value={value}>{({ clear: ar ? 'صافٍ' : 'Clair', rain: ar ? 'مطر' : 'Pluie', cold: ar ? 'برد' : 'Froid', heat: ar ? 'حر' : 'Chaleur', other: ar ? 'آخر' : 'Autre' })[value]}</SelectItem>)}</SelectContent></Select></div>
                  <div><Label>{ar ? 'أثر الطقس %' : 'Impact météo %'}</Label><Input type="number" min="-80" max="200" step="any" value={item.weather_impact_pct} onChange={event => updateAdjustment(day, { weather_impact_pct: event.target.value })} className="mt-1" /></div>
                  <div><Label>{ar ? 'الحدث المحلي' : 'Événement local'}</Label><Input maxLength={200} value={item.event_label} onChange={event => updateAdjustment(day, { event_label: event.target.value })} className="mt-1" placeholder={ar ? 'اختياري' : 'Optionnel'} /></div>
                  <div><Label>{ar ? 'أثر الحدث %' : 'Impact événement %'}</Label><Input type="number" min="-80" max="200" step="any" value={item.event_impact_pct} onChange={event => updateAdjustment(day, { event_impact_pct: event.target.value })} className="mt-1" /></div>
                  <div className="flex items-end text-xs text-muted-foreground">×{number((1 + Number(item.weather_impact_pct || 0) / 100) * (1 + Number(item.event_impact_pct || 0) / 100), 3)}</div>
                </div>;
              })}
            </div>
          </CardContent>
        </Card>

        {forecast ? <>
          <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-4" data-testid="demand-forecast-status">
            <Badge>{statusLabel(forecast.status)}</Badge><span>{forecast.start_date} · {forecast.forecast_day_count} {ar ? 'أيام' : 'jours'}</span><span className="text-xs text-muted-foreground">{ar ? 'تاريخ مكتمل' : 'Historique complet'}: {forecast.history_days_with_sales}/{forecast.history_days}</span><span className="ms-auto font-mono text-xs">SHA-256 {forecast.input_hash?.slice(0, 12)}…</span>
          </div>
          {forecast.data_flags?.length > 0 && <div className="flex gap-2 rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900"><AlertTriangle className="h-5 w-5 shrink-0" /><p>{forecast.data_flags.join(' · ')}</p></div>}
          <Card>
            <CardHeader><CardTitle className="flex items-center gap-2"><Users className="h-5 w-5" />{ar ? 'الطلب اليومي وجدول العمالة المقترح' : 'Demande quotidienne et planning suggéré'}</CardTitle></CardHeader>
            <CardContent className="p-0"><div className="overflow-x-auto"><table className="w-full min-w-[1000px] text-sm"><thead className="bg-muted/50 text-xs"><tr>{[ar ? 'اليوم' : 'Date', ar ? 'الإيراد المتوقع' : 'Revenu prévu', ar ? 'كمية الأطباق' : 'Qté plats', ar ? 'المعامل' : 'Facteur', ar ? 'ساعات العمل المطلوبة' : 'Heures requises', ar ? 'الموظفون المقترحون' : 'Équipe suggérée', ar ? 'ساعات مجدولة' : 'Heures planifiées', ar ? 'الطقس/الحدث' : 'Météo/événement'].map(label => <th key={label} className="p-3 text-start font-medium">{label}</th>)}</tr></thead><tbody>{forecast.days.map(day => <tr key={day.date} className="border-t" data-testid={`forecast-day-${day.date}`}><td className="p-3 font-medium">{day.date}</td><td className="p-3 font-mono">{number(day.predicted_revenue)}</td><td className="p-3 font-mono">{number(day.predicted_dish_quantity, 3)}</td><td className="p-3 font-mono">×{number(day.adjustment_factor, 3)}</td><td className="p-3">{nullable(day.schedule.required_labor_hours)}</td><td className="p-3"><Badge>{nullable(day.schedule.suggested_staff)}</Badge>{day.schedule.capacity_capped && <p className="mt-1 text-xs text-amber-700">{ar ? 'بلغ الحد الأقصى' : 'Capacité plafonnée'}</p>}</td><td className="p-3">{nullable(day.schedule.scheduled_labor_hours)}</td><td className="p-3 text-xs">{day.adjustment.weather}{day.adjustment.event_label ? ` · ${day.adjustment.event_label}` : ''}</td></tr>)}</tbody></table></div></CardContent>
          </Card>

          <div className="grid gap-4 xl:grid-cols-2">
            <Card><CardHeader><CardTitle>{ar ? 'توقع الأطباق' : 'Prévision des plats'}</CardTitle></CardHeader><CardContent className="p-0"><div className="max-h-[520px] overflow-auto"><table className="w-full min-w-[600px] text-sm"><thead className="bg-muted/50 text-xs"><tr><th className="p-3 text-start">{ar ? 'الطبق' : 'Plat'}</th><th className="p-3 text-start">{ar ? 'إجمالي الكمية' : 'Qté totale'}</th><th className="p-3 text-start">{ar ? 'الإيراد' : 'Revenu'}</th><th className="p-3 text-start">{ar ? 'التفصيل اليومي' : 'Détail quotidien'}</th></tr></thead><tbody>{forecast.dish_forecasts.map(row => <tr key={row.product_id} className="border-t align-top" data-testid={`forecast-dish-${row.product_id}`}><td className="p-3 font-medium">{ar ? row.name_ar : row.name}</td><td className="p-3 font-mono">{number(row.total_predicted_qty, 3)}</td><td className="p-3 font-mono">{number(row.total_predicted_revenue)}</td><td className="p-3 text-xs" dir="ltr">{row.daily_quantities.map((quantity, index) => `${forecast.days[index].date.slice(5)}: ${number(quantity, 2)}`).join(' | ')}</td></tr>)}</tbody></table>{!forecast.dish_forecasts.length && <p className="p-8 text-center text-muted-foreground">{ar ? 'لا مبيعات تاريخية كافية.' : 'Pas d’historique de ventes.'}</p>}</div></CardContent></Card>
            <Card><CardHeader><CardTitle>{ar ? 'توقع استهلاك المكونات من لقطات البيع' : 'Prévision ingrédients depuis les snapshots'}</CardTitle></CardHeader><CardContent className="p-0"><div className="max-h-[520px] overflow-auto"><table className="w-full min-w-[520px] text-sm"><thead className="bg-muted/50 text-xs"><tr><th className="p-3 text-start">{ar ? 'المكوّن' : 'Composant'}</th><th className="p-3 text-start">{ar ? 'الإجمالي' : 'Total'}</th><th className="p-3 text-start">{ar ? 'التفصيل اليومي' : 'Détail quotidien'}</th></tr></thead><tbody>{forecast.ingredient_forecasts.map(row => <tr key={row.product_id} className="border-t align-top"><td className="p-3 font-medium">{ar ? row.name_ar : row.name}</td><td className="p-3 font-mono">{number(row.total_predicted_qty, 3)}</td><td className="p-3 text-xs" dir="ltr">{row.daily_quantities.map((quantity, index) => `${forecast.days[index].date.slice(5)}: ${number(quantity, 2)}`).join(' | ')}</td></tr>)}</tbody></table>{!forecast.ingredient_forecasts.length && <p className="p-8 text-center text-muted-foreground">{ar ? 'لا استهلاك وصفات محفوظًا في التاريخ.' : 'Aucune consommation snapshot historique.'}</p>}</div></CardContent></Card>
          </div>

          <Card>
            <CardHeader><CardTitle className="flex items-center gap-2"><WalletCards className="h-5 w-5" />{ar ? 'التدفق النقدي التقديري — 14 يومًا' : 'Trésorerie estimée — 14 jours'}</CardTitle></CardHeader>
            <CardContent className="space-y-3"><p className="text-xs text-muted-foreground">{ar ? `رصيد الافتتاح الحالي ${number(forecast.cash_forecast.opening_cash)} دج. يُطرح إجمالي المسودات الخاملة في أول يوم كافتراض متحفظ، والثابت والعمالة مستحقات تحليلية وليست مدفوعات مسجلة.` : `Solde d’ouverture ${number(forecast.cash_forecast.opening_cash)} DZD. Les brouillons sont supposés payés le premier jour ; fixes et main-d’œuvre sont des charges analytiques.`}</p><div className="overflow-x-auto"><table className="w-full min-w-[1050px] text-sm"><thead className="bg-muted/50 text-xs"><tr>{[ar ? 'اليوم' : 'Date', ar ? 'داخل متوقع' : 'Entrée prévue', ar ? 'مسودات شراء' : 'Brouillons achats', ar ? 'ثابت مستحق' : 'Fixes courus', ar ? 'عمالة مستحقة' : 'Main-d’œuvre', ar ? 'صافي اليوم' : 'Net jour', ar ? 'الإغلاق التقديري' : 'Clôture estimée'].map(label => <th key={label} className="p-3 text-start font-medium">{label}</th>)}</tr></thead><tbody>{forecast.cash_forecast.days.map(day => <tr key={day.date} className={`border-t ${day.negative_cash ? 'bg-red-50/60' : ''}`} data-testid={`cash-forecast-${day.date}`}><td className="p-3">{day.date}</td><td className="p-3 font-mono">{number(day.forecast_inflow)}</td><td className="p-3 font-mono">{number(day.draft_purchase_outflow)}</td><td className="p-3 font-mono">{number(day.fixed_cost_accrual)}</td><td className="p-3 font-mono">{number(day.labor_accrual)}</td><td className="p-3 font-mono">{number(day.estimated_net_cash)}</td><td className={`p-3 font-mono font-bold ${day.negative_cash ? 'text-red-700' : ''}`}>{number(day.estimated_closing_cash)}</td></tr>)}</tbody></table></div></CardContent>
          </Card>
        </> : <Card><CardContent className="py-14 text-center"><CloudRain className="mx-auto mb-4 h-12 w-12 text-muted-foreground" /><p>{ar ? 'لا يوجد تنبؤ محفوظ بعد.' : 'Aucune prévision enregistrée.'}</p></CardContent></Card>}
        <Card><CardHeader><CardTitle>{ar ? 'التنبؤات المحفوظة' : 'Prévisions enregistrées'}</CardTitle></CardHeader><CardContent className="flex flex-wrap gap-2">{forecasts.map(item => <Button key={item.id} size="sm" variant={forecast?.id === item.id ? 'default' : 'outline'} onClick={() => loadForecast(item.id)}>{item.start_date} · {statusLabel(item.status)}</Button>)}</CardContent></Card>
      </>}

      {section === 'waste' && <div className="grid gap-4 xl:grid-cols-3">
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Trash2 className="h-5 w-5" />{ar ? 'تسجيل هالك فعلي' : 'Enregistrer une perte réelle'}</CardTitle></CardHeader>
          <CardContent className="space-y-4">
            <div className="flex gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900"><AlertTriangle className="h-4 w-4 shrink-0" /><p>{ar ? 'هذا الإجراء يخصم المخزون فورًا ويسجل التكلفة. التوصيات والتنبؤات ومسودات الشراء لا تفعل ذلك.' : 'Cette action déduit le stock immédiatement. Les prévisions et brouillons ne le font pas.'}</p></div>
            <div><Label>{ar ? 'المنتج/المكوّن' : 'Produit/composant'}</Label><Select value={wasteForm.product_id} onValueChange={product_id => setWasteForm({ ...wasteForm, product_id })}><SelectTrigger className="mt-1" data-testid="waste-product-select"><SelectValue placeholder={ar ? 'اختر المنتج' : 'Choisir le produit'} /></SelectTrigger><SelectContent>{products.filter(product => !product.is_non_stockable).map(product => <SelectItem key={product.id} value={product.id}>{productName(product)} · {number(product.quantity, 3)} {product.unit_of_measure || product.unit || ''}</SelectItem>)}</SelectContent></Select></div>
            <div><Label>{ar ? 'الكمية' : 'Quantité'}</Label><Input type="number" min="0.000001" step="any" value={wasteForm.quantity} onChange={event => setWasteForm({ ...wasteForm, quantity: event.target.value })} className="mt-1" data-testid="waste-quantity" /></div>
            <div><Label>{ar ? 'السبب' : 'Motif'}</Label><Input value={wasteForm.reason} onChange={event => setWasteForm({ ...wasteForm, reason: event.target.value })} className="mt-1" placeholder={ar ? 'تالف / مسكوب / منتهي الصلاحية' : 'Périmé / renversé'} data-testid="waste-reason" /></div>
            <Button onClick={recordWaste} disabled={!wasteForm.product_id || Number(wasteForm.quantity) <= 0 || working === 'waste'} className="w-full" data-testid="record-waste-btn">{ar ? 'تأكيد الهالك وخصم المخزون' : 'Confirmer et déduire le stock'}</Button>
          </CardContent>
        </Card>
        <Card className="xl:col-span-2">
          <CardHeader><CardTitle>{ar ? 'سجل الهالك — آخر 30 يومًا' : 'Registre des pertes — 30 jours'}</CardTitle></CardHeader>
          <CardContent className="p-0"><div className="max-h-[650px] overflow-auto"><table className="w-full min-w-[650px] text-sm"><thead className="bg-muted/50 text-xs"><tr>{[ar ? 'التاريخ' : 'Date', ar ? 'المنتج' : 'Produit', ar ? 'الكمية' : 'Quantité', ar ? 'تكلفة الوحدة' : 'Coût unitaire', ar ? 'الإجمالي' : 'Total', ar ? 'السبب' : 'Motif'].map(label => <th key={label} className="p-3 text-start">{label}</th>)}</tr></thead><tbody>{wasteList.map(item => <tr key={item.id} className="border-t" data-testid={`waste-row-${item.id}`}><td className="p-3 text-xs">{new Date(item.created_at).toLocaleString(ar ? 'ar-DZ' : 'fr-FR')}</td><td className="p-3 font-medium">{item.product_name}</td><td className="p-3 font-mono">{number(item.quantity, 4)}</td><td className="p-3 font-mono">{number(item.unit_cost)}</td><td className="p-3 font-mono">{number(item.total_cost)}</td><td className="p-3">{item.reason || '—'}</td></tr>)}</tbody></table>{!wasteList.length && <p className="p-10 text-center text-muted-foreground">{ar ? 'لا هالك مسجلًا في الفترة.' : 'Aucune perte sur la période.'}</p>}</div></CardContent>
        </Card>
      </div>}

      <div className="flex items-start gap-2 text-xs text-muted-foreground"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" /><p>{ar ? 'التنبؤ والجدولة والتدفق النقدي مخرجات تخطيطية فقط. تأكيد مسودة الشراء يتم حصريًا من صفحة المشتريات القائمة.' : 'Prévision, planning et trésorerie sont analytiques. La confirmation d’achat reste exclusive à la page Achats existante.'}</p></div>
    </div>
  );
}
