// p667: صفحة «التكاليف» — دمج العمال والمصاريف في سطح واحد.
// تكلفة اليوم = أجور الحاضرين + الحصة اليومية من التكاليف الدورية + مصاريف اليوم.
// تسديد مستحقات كل عامل، وتسديد كل تكلفة دورية لدورتها الحالية بنقرة.
import { useState, useEffect, useCallback, useMemo } from 'react';
import apiClient from '../lib/apiClient';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { onEvent, startRealtime } from '../lib/realtime';
import { useLocation, useNavigate } from 'react-router-dom';
import WorkersPage from './WorkersPage';
import ExpensesPage from './ExpensesPage';
import CostControlPage from './CostControlPage';
import { localDateKey } from '../lib/periodRanges';
import { Layout } from '../components/Layout';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../components/ui/dialog';
import {
  Wallet, Users, Receipt, RefreshCw, HandCoins, Banknote, QrCode,
  Copy, Briefcase, Trash2, Plus, TrendingUp, Link2, CheckCircle2,
  CalendarClock
} from 'lucide-react';
import { QRCodeSVG } from 'qrcode.react';
import { toast } from 'sonner';

const fmt = (n) => (Number(n) || 0).toLocaleString('fr-FR');
const PERIOD_AR = { weekly: 'أسبوعي', monthly: 'شهري', quarterly: 'ربع سنوي', yearly: 'سنوي' };
const STATUS_AR = { new: 'جديد', contacted: 'تم الاتصال', hired: 'تم التوظيف', rejected: 'مرفوض' };

const SECTIONS = ['overview', 'workers', 'expenses', 'control'];
const sectionFromUrl = (pathname, search) => {
  const q = new URLSearchParams(search || '').get('section');
  if (SECTIONS.includes(q)) return q;
  if (pathname.endsWith('/workers')) return 'workers';
  if (pathname.endsWith('/expenses')) return 'expenses';
  if (pathname.endsWith('/cost-control')) return 'control';
  return 'overview';
};

export default function CostsPage() {
  const { language } = useLanguage();
  const isAr = language === 'ar';
  const location = useLocation();
  const navigate = useNavigate();
  const today = localDateKey();
  const [section, setSection] = useState(() => sectionFromUrl(location.pathname, location.search));
  const [unified, setUnified] = useState(null);

  useEffect(() => {
    setSection(sectionFromUrl(location.pathname, location.search));
  }, [location.pathname, location.search]);

  const chooseSection = (next) => {
    setSection(next);
    navigate(next === 'overview' ? '/costs' : `/costs?section=${next}`, { replace: true });
  };

  const [date, setDate] = useState(today);
  const [sum, setSum] = useState(null);      // ملخص التكاليف
  const [boxId, setBoxId] = useState('');
  const [busy, setBusy] = useState(false);

  // سلفة / تسديد عامل
  const [moneyOpen, setMoneyOpen] = useState(null); // {kind, worker}
  const [moneyAmt, setMoneyAmt] = useState('');
  const [moneyNotes, setMoneyNotes] = useState('');

  // QR عامل
  const [qr, setQr] = useState(null);

  // مصروف سريع
  const [expOpen, setExpOpen] = useState(false);
  const [expTitle, setExpTitle] = useState('');
  const [expAmt, setExpAmt] = useState('');

  // طلبات التوظيف
  const [appsOpen, setAppsOpen] = useState(false);
  const [apps, setApps] = useState(null);    // {items, counts}
  const [appFilter, setAppFilter] = useState('new');
  const [appPosFilter, setAppPosFilter] = useState('all'); // p673: فلترة حسب نوع العمل
  const [photoView, setPhotoView] = useState(null); // p673: عرض صورة المتقدم مكبّرة

  // p672: كائن user عند دخول المطعم يخزّن معرّف المطعم في id (وليس tenant_id) — كان الرابط يُبنى /jobs/ ويحوّل للرئيسية!
  const tenantId = useMemo(() => {
    try {
      const u = JSON.parse(localStorage.getItem('user') || '{}');
      let jwtTid = '';
      const t = localStorage.getItem('token') || '';
      if (t.split('.').length === 3) {
        const b64 = t.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
        jwtTid = JSON.parse(decodeURIComponent(escape(atob(b64)))).tenant_id || '';
      }
      return u.tenant_id || jwtTid || u.id || '';
    } catch (_e) { return ''; }
  }, []);
  const effJobsTid = (apps && apps.tenant_id) || tenantId;
  const jobsUrl = useMemo(() => {
    if (!effJobsTid) return '';
    const origin = window.location.hostname.endsWith('nt-commerce.net') ? window.location.origin : 'https://nt-commerce.net';
    return `${origin}/jobs/${effJobsTid}`;
  }, [effJobsTid]);

  const fetchAll = useCallback(async () => {
    try {
      const [s, b, a, u] = await Promise.all([
        apiClient.get(`/restaurant/costs-summary?date=${date}`),
        apiClient.get('/cash-boxes').catch(() => ({ data: [] })),
        apiClient.get('/restaurant/job-applications').catch(() => ({ data: { items: [], counts: {} } })),
        apiClient.get(`/restaurant/costs-unified?start_date=${date}&end_date=${date}`).catch(() => ({ data: null })),
      ]);
      setSum(s.data);
      setUnified(u.data);
      const boxes = Array.isArray(b.data) ? b.data : (b.data?.items || []);
      setBoxId(prev => prev || (boxes[0]?.id || ''));
      setApps(a.data);
    } catch (_e) { /* صامت */ }
  }, [date]);

  useEffect(() => { fetchAll(); }, [fetchAll]);

  // p674-F2: جلب خفيف لطلبات التوظيف فقط + تحديث فوري عبر أحداث SSE واستطلاع احتياطي كل 12 ثانية
  const fetchApps = useCallback(async () => {
    try {
      const r = await apiClient.get('/restaurant/job-applications');
      setApps(r.data);
      return r.data;
    } catch (_e) { return null; }
  }, []);

  useEffect(() => {
    try { startRealtime(); } catch (_e) {}
    let baselineNew = null;
    const tick = async () => {
      const d = await fetchApps();
      if (d && d.counts) {
        const nNew = Number(d.counts.new || 0);
        if (baselineNew !== null && nNew > baselineNew) {
          toast.success(isAr ? `وصلت ${nNew - baselineNew} طلبات توظيف جديدة` : `${nNew - baselineNew} nouvelles candidatures`);
        }
        baselineNew = nNew;
      }
    };
    tick();
    const un = onEvent('job_application.created', (payload) => {
      baselineNew = null;
      fetchApps();
      toast.success(isAr ? `طلب توظيف جديد: ${(payload && payload.name) || ''}` : 'Nouvelle candidature reçue');
    });
    const timer = setInterval(() => { if (!document.hidden) tick(); }, 12000);
    const onVis = () => { if (!document.hidden) tick(); };
    document.addEventListener('visibilitychange', onVis);
    window.addEventListener('focus', onVis);
    return () => { clearInterval(timer); try { un && un(); } catch (_e) {} document.removeEventListener('visibilitychange', onVis); window.removeEventListener('focus', onVis); };
  }, [fetchApps, isAr]);

  const toggleAtt = async (w) => {
    try {
      await apiClient.post(`/restaurant/workers/${w.id}/attendance`, { date, present: !w.present });
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const openMoney = (kind, w) => {
    setMoneyOpen({ kind, worker: w });
    setMoneyAmt(kind === 'payout' && w.balance > 0 ? String(w.balance) : '');
    setMoneyNotes('');
  };

  const submitMoney = async () => {
    const amt = Number(moneyAmt);
    if (!amt || amt <= 0) { toast.error(isAr ? 'أدخل مبلغًا صحيحًا' : 'Montant invalide'); return; }
    const { kind, worker } = moneyOpen;
    setBusy(true);
    try {
      // p672: عملية واحدة ذرّية — المصروف + الصندوق + خصم رصيد العامل معًا أو لا شيء
      await apiClient.post(`/restaurant/workers/${worker.id}/settle`, {
        kind, amount: amt, payment_method: boxId || 'cash', notes: moneyNotes.trim(), date,
      });
      toast.success(kind === 'advance'
        ? (isAr ? 'سُجّلت السلفة وخُصمت من استحقاق العامل' : 'Avance enregistrée')
        : (isAr ? 'سُجّل التسديد وخُصم من الرصيد المتبقي للعامل' : 'Paiement enregistré'));
      setMoneyOpen(null);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setBusy(false); }
  };

  const settleRecurring = async (r) => {
    if (!window.confirm(isAr ? `تسديد «${r.title}» (${fmt(r.amount)} دج) عن هذه الدورة؟` : 'Regler ?')) return;
    setBusy(true);
    try {
      await apiClient.post(`/restaurant/costs-summary/settle-recurring/${r.id}`);
      toast.success(isAr ? `سُدّدت «${r.title}»` : 'Regle');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setBusy(false); }
  };

  const quickExpense = async () => {
    const amt = Number(expAmt);
    if (!expTitle.trim()) { toast.error(isAr ? 'أدخل عنوان المصروف' : 'Titre requis'); return; }
    if (!amt || amt <= 0) { toast.error(isAr ? 'أدخل مبلغًا صحيحًا' : 'Montant invalide'); return; }
    setBusy(true);
    try {
      await apiClient.post('/expenses', {
        title: expTitle.trim(), category: 'متفرقات', amount: amt,
        payment_method: boxId || '',
      });
      toast.success(isAr ? 'سُجّل المصروف' : 'Depense ajoutee');
      setExpOpen(false); setExpTitle(''); setExpAmt('');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setBusy(false); }
  };

  const openQr = async (w) => {
    setQr({ worker: w, url: '' });
    try {
      const r = await apiClient.get(`/restaurant/workers/${w.id}/qr`);
      setQr({ worker: w, url: `${window.location.origin}${r.data?.portal_path || ''}` });
    } catch (e) { toast.error(errText(e)); setQr(null); }
  };

  const copyText = async (txt, msg) => {
    try { await navigator.clipboard.writeText(txt); toast.success(msg || (isAr ? 'نُسخ' : 'Copie')); }
    catch (_e) { toast.error(isAr ? 'تعذّر النسخ' : 'Copie impossible'); }
  };

  const setAppStatus = async (a, st) => {
    try {
      await apiClient.put(`/restaurant/job-applications/${a.id}`, { status: st });
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const delApp = async (a) => {
    if (!window.confirm(isAr ? `حذف طلب «${a.name}»؟` : 'Supprimer ?')) return;
    try { await apiClient.delete(`/restaurant/job-applications/${a.id}`); fetchAll(); }
    catch (e) { toast.error(errText(e)); }
  };

  const newApps = apps?.counts?.new || 0;
  const allAppPositions = useMemo(() => {
    const set = new Set(apps?.positions || []);
    (apps?.items || []).forEach(a => { const p = (a.position || '').trim(); if (p) set.add(p); });
    return Array.from(set).sort((a, b) => a.localeCompare(b, 'ar'));
  }, [apps]);
  const posCounts = useMemo(() => {
    const m = {};
    (apps?.items || []).forEach(a => { const p = (a.position || '').trim(); if (p) m[p] = (m[p] || 0) + 1; });
    return m;
  }, [apps]);
  const filteredApps = (apps?.items || []).filter(a => {
    if (appFilter !== 'all' && a.status !== appFilter) return false;
    if (appPosFilter === 'all') return true;
    if (appPosFilter === '__none') return !(a.position || '').trim();
    return (a.position || '').trim() === appPosFilter;
  });

  return (
    <Layout>
      <div className="space-y-3" dir="rtl">
        {/* الترويسة */}
        <div className="flex items-center justify-between flex-wrap gap-2">
          <h1 className="text-xl font-black flex items-center gap-2">
            <Wallet className="h-5 w-5" />{isAr ? 'نظام التكاليف والعمال والمخزون' : 'Coûts, ouvriers et stock'}
          </h1>
          <div className="flex items-center gap-2 flex-wrap">
            {section === 'overview' && <Input type="date" value={date} onChange={e => setDate(e.target.value)} className="h-10 w-40" data-testid="costs-date" />}
            <Button variant="outline" size="sm" onClick={fetchAll} data-testid="costs-refresh"><RefreshCw className="h-4 w-4" /></Button>
            <Button variant="outline" size="sm" className="gap-1" disabled={!jobsUrl} onClick={() => copyText(jobsUrl, isAr ? 'نُسخ رابط التوظيف — انشره حيث تريد' : 'Lien copié')} data-testid="costs-jobs-link">
              <Link2 className="h-4 w-4" />{isAr ? 'نسخ رابط التوظيف' : 'Copier lien emploi'}
            </Button>
            {jobsUrl && (
              <a href={jobsUrl} target="_blank" rel="noopener noreferrer" data-testid="costs-jobs-open"
                className="inline-flex items-center gap-1 h-9 px-3 rounded-md border text-xs font-bold text-emerald-700 border-emerald-300 bg-emerald-50 hover:bg-emerald-100">
                {isAr ? 'فتح الرابط للتأكد' : 'Vérifier le lien'}
              </a>
            )}
            <Button variant="outline" size="sm" className="gap-1 relative" onClick={() => setAppsOpen(true)} data-testid="costs-apps-open">
              <Briefcase className="h-4 w-4" />{isAr ? 'طلبات التوظيف' : 'Candidatures'}
              {newApps > 0 && <span className="absolute -top-1.5 -left-1.5 bg-red-600 text-white text-[10px] font-bold rounded-full h-5 min-w-5 px-1 flex items-center justify-center" data-testid="costs-apps-badge">{newApps}</span>}
            </Button>
          </div>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-4 gap-2 rounded-xl border bg-muted/30 p-2" data-testid="unified-costs-tabs">
          {[
            ['overview', isAr ? 'الملخص الموحّد' : 'Vue unifiée'],
            ['workers', isAr ? 'العمال والرواتب' : 'العمال'],
            ['expenses', isAr ? 'المصاريف' : 'المصاريف'],
            ['control', isAr ? 'ضبط التكاليف والمخزون' : 'ضبط التكاليف'],
          ].map(([key, label]) => (
            <Button key={key} variant={section === key ? 'default' : 'outline'} className="font-bold"
              onClick={() => chooseSection(key)} data-testid={`costs-section-${key}`}>{label}</Button>
          ))}
        </div>

        {section === 'workers' ? <div className="pt-2" data-testid="hub-workers-embedded"><WorkersPage embedded /></div> :
         section === 'expenses' ? <div className="pt-2" data-testid="hub-expenses-embedded"><ExpensesPage embedded /></div> :
         section === 'control' ? <div className="pt-2" data-testid="hub-control-embedded"><CostControlPage embedded /></div> : (
        <>
        {/* بطاقات الملخص الموحّد بلا ازدواج */}

        {unified && (
          <div className="space-y-2" data-testid="unified-costs-summary">
            <div className="rounded-xl border-2 border-primary/30 bg-primary/5 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground mb-2">
                <b className="text-foreground">{isAr ? 'الصورة الكلية المترابطة للفترة المحددة' : 'Vue consolidée'}</b>
                <span dir="ltr">{unified.start_date} — {unified.end_date}</span>
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-2">
                {[
                  ['الإيرادات', unified.revenue, 'text-emerald-700'],
                  ['التكلفة الكلية (مع COGS)', unified.totals.total_cost, 'text-primary'],
                  ['النتيجة بعد كل التكاليف', unified.totals.net_result, unified.totals.net_result >= 0 ? 'text-emerald-700' : 'text-red-700'],
                  ['أجور العمال (حضور)', unified.totals.labor_wages, 'text-orange-700'],
                  ['الحصة الاستحقاقية للثابتة', unified.totals.recurring_accrual, 'text-blue-700'],
                  ['مصاريف تشغيل (بلا سلف/تسديد دوري)', unified.totals.operating_expenses, 'text-purple-700'],
                  ['تكلفة البضاعة المباعة COGS', unified.totals.cogs, ''],
                  ['تكلفة الهدر والهالك', unified.totals.waste_cost, 'text-red-700'],
                  ['تكلفة وجبات الموظفين', unified.totals.staff_meal_cost, 'text-amber-700'],
                ].map(([label, value, cls], idx) => (
                  <div key={label} className="rounded-lg bg-background border p-2.5 text-center" data-testid={`unified-cost-card-${idx}`}>
                    <div className="text-[11px] font-semibold text-muted-foreground leading-4">{label}</div>
                    <div className={`text-base font-black mt-1 ${cls}`}>{fmt(value)}</div>
                    <div className="text-[10px] text-muted-foreground">دج</div>
                  </div>
                ))}
              </div>
            </div>
            <div className="rounded-xl border bg-muted/30 p-3 text-xs space-y-2" data-testid="unified-cash-not-added">
              <b>{isAr ? 'حركات نقدية للمتابعة — غير مضافة مرة أخرى إلى التكلفة:' : 'Flux de trésorerie (non additionnés) :'}</b>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                <span>{isAr ? 'تسديد عمال' : 'Paiements'}: <b>{fmt(unified.cash_movements_not_added_again.worker_payouts)}</b></span>
                <span>{isAr ? 'سلف عمال' : 'Avances'}: <b>{fmt(unified.cash_movements_not_added_again.worker_advances)}</b></span>
                <span>{isAr ? 'مدفوعات التكاليف الدورية' : 'الدورية'}: <b>{fmt(unified.cash_movements_not_added_again.recurring_payments)}</b></span>
                <span>{isAr ? 'مشتريات مدفوعة' : 'Achats payés'}: <b>{fmt(unified.cash_movements_not_added_again.purchases_paid)}</b></span>
                <span>{isAr ? 'قيمة المخزون الحالية' : 'Stock value'}: <b>{fmt(unified.inventory.stock_value)}</b></span>
              </div>
              <p className="text-muted-foreground">{isAr ? 'المشتريات تدخل المخزون ولا تُجمع فوق تكلفة البضاعة المباعة. الأجور تُحسب من الحضور، والتكاليف الثابتة من الاستحقاق، والسحب والتسديد لا يُكرران في المصروف.' : 'No double counting.'}</p>
            </div>
          </div>
        )}

        {/* العمال والأجور */}
        <div className="rounded-xl border overflow-hidden" data-testid="costs-workers">
          <div className="bg-muted/60 px-3 py-2 text-sm font-bold flex items-center gap-2">
            <Users className="h-4 w-4" />{isAr ? 'العمال والأجور' : 'Employes'}
          </div>
          {(sum?.wages_workers || []).length === 0 ? (
            <p className="text-center text-muted-foreground py-6 text-sm">{isAr ? 'لا عمال' : 'Aucun'}</p>
          ) : (sum?.wages_workers || []).map(w => (
            <div key={w.id} className="flex items-center gap-2 px-3 py-2 border-t text-sm flex-wrap" data-testid={`costs-worker-${w.id}`}>
              <div className="min-w-0 flex-1">
                <div className="font-bold truncate">{w.name}</div>
                {w.role && <div className="text-[10px] text-muted-foreground truncate">{w.role}</div>}
              </div>
              <button onClick={() => toggleAtt(w)} data-testid={`costs-att-${w.id}`}
                className={`px-2.5 py-1 rounded-full text-[11px] font-bold border ${w.present ? 'bg-emerald-600 text-white border-emerald-600' : 'bg-background'}`}>
                {w.present ? (isAr ? 'حاضر' : 'Present') : (isAr ? 'غائب' : 'Absent')}
              </button>
              <div className="text-center w-20">
                <div className="text-[10px] text-muted-foreground">{isAr ? 'الأجرة' : 'Salaire'}</div>
                <div className="font-bold">{fmt(w.daily_wage)}</div>
              </div>
              <div className={`text-center w-24 font-black ${w.balance > 0 ? 'text-red-600' : 'text-emerald-600'}`}>
                <div className="text-[10px] font-normal text-muted-foreground">{isAr ? 'الرصيد' : 'Solde'}</div>
                {fmt(w.balance)}
              </div>
              <div className="flex items-center gap-1">
                <Button variant="outline" size="sm" className="h-8 px-2 text-xs" disabled={w.balance <= 0}
                  onClick={() => openMoney('payout', w)} data-testid={`costs-payout-${w.id}`}>
                  <Banknote className="h-3.5 w-3.5 ml-1" />{isAr ? 'تسديد' : 'Payer'}
                </Button>
                <Button variant="outline" size="sm" className="h-8 px-2 text-xs"
                  onClick={() => openMoney('advance', w)} data-testid={`costs-advance-${w.id}`}>
                  <HandCoins className="h-3.5 w-3.5 ml-1" />{isAr ? 'سلفة' : 'Avance'}
                </Button>
                <Button variant="ghost" size="sm" className="h-8 px-2" onClick={() => openQr(w)} data-testid={`costs-qr-${w.id}`}>
                  <QrCode className="h-4 w-4" />
                </Button>
              </div>
            </div>
          ))}
        </div>

        {/* التكاليف الثابتة الدورية */}
        <div className="rounded-xl border overflow-hidden" data-testid="costs-recurring">
          <div className="bg-muted/60 px-3 py-2 text-sm font-bold flex items-center gap-2">
            <CalendarClock className="h-4 w-4" />{isAr ? 'التكاليف الثابتة الدورية — تُحسب يوميًا من الشهرية' : 'Charges fixes'}
          </div>
          {(sum?.recurring || []).length === 0 ? (
            <p className="text-center text-muted-foreground py-6 text-sm">{isAr ? 'لا تكاليف دورية — أضفها من صفحة المصاريف بخيار «متكرر»' : 'Aucune'}</p>
          ) : (sum?.recurring || []).map(r => (
            <div key={r.id} className="flex items-center gap-2 px-3 py-2 border-t text-sm flex-wrap" data-testid={`costs-rec-${r.id}`}>
              <div className="min-w-0 flex-1">
                <div className="font-bold truncate">{r.title}</div>
                <div className="text-[10px] text-muted-foreground">{r.category}</div>
              </div>
              <div className="text-center w-24">
                <div className="font-bold">{fmt(r.amount)} <span className="text-[10px] font-normal text-muted-foreground">/ {PERIOD_AR[r.period] || r.period}</span></div>
                <div className="text-[10px] text-muted-foreground">{isAr ? `يوميًا ${fmt(r.daily_share)} · شهريًا ${fmt(r.monthly_eq)}` : ''}</div>
              </div>
              {r.settled ? (
                <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-bold bg-emerald-100 text-emerald-700" data-testid={`costs-rec-settled-${r.id}`}>
                  <CheckCircle2 className="h-3.5 w-3.5" />{isAr ? `مسددة حتى ${r.next_due}` : 'Payee'}
                </span>
              ) : (
                <Button size="sm" className="h-8 px-3 text-xs" disabled={busy}
                  onClick={() => settleRecurring(r)} data-testid={`costs-rec-settle-${r.id}`}>
                  <Banknote className="h-3.5 w-3.5 ml-1" />{isAr ? 'تسديد' : 'Payer'}
                </Button>
              )}
            </div>
          ))}
        </div>

        {/* مصاريف اليوم */}
        <div className="rounded-xl border overflow-hidden" data-testid="costs-expenses">
          <div className="bg-muted/60 px-3 py-2 text-sm font-bold flex items-center justify-between">
            <span className="flex items-center gap-2"><Receipt className="h-4 w-4" />{isAr ? 'مصاريف هذا اليوم' : 'Depenses du jour'}</span>
            <Button variant="outline" size="sm" className="h-7 text-xs gap-1" onClick={() => setExpOpen(true)} data-testid="costs-exp-add-open">
              <Plus className="h-3.5 w-3.5" />{isAr ? 'مصروف' : 'Ajouter'}
            </Button>
          </div>
          {(sum?.expenses_today_items || []).length === 0 ? (
            <p className="text-center text-muted-foreground py-6 text-sm">{isAr ? 'لا مصاريف في هذا التاريخ' : 'Aucune'}</p>
          ) : (sum?.expenses_today_items || []).map(e => (
            <div key={e.id} className="flex items-center justify-between px-3 py-2 border-t text-sm" data-testid={`costs-exp-${e.id}`}>
              <div className="min-w-0">
                <span className="font-bold">{e.title}</span>
                <span className="text-[10px] text-muted-foreground"> · {e.category}{e.by ? ` · ${e.by}` : ''}</span>
              </div>
              <span className="font-bold text-purple-600" dir="ltr">{fmt(e.amount)}</span>
            </div>
          ))}
        </div>

        </>
        )
        }

        {/* سلفة / تسديد عامل */}
        <Dialog open={!!moneyOpen} onOpenChange={(o) => !o && setMoneyOpen(null)}>
          <DialogContent dir="rtl" data-testid="costs-money-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                {moneyOpen?.kind === 'advance' ? <HandCoins className="h-4 w-4" /> : <Banknote className="h-4 w-4" />}
                {moneyOpen?.kind === 'advance'
                  ? (isAr ? `سلفة — ${moneyOpen?.worker?.name || ''}` : 'Avance')
                  : (isAr ? `تسديد مستحقات — ${moneyOpen?.worker?.name || ''}` : 'Paiement')}
              </DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              {moneyOpen?.kind === 'payout' && (
                <p className="text-xs text-muted-foreground">{isAr ? `الرصيد الحالي: ${fmt(moneyOpen?.worker?.balance || 0)} دج` : ''}</p>
              )}
              <Input type="number" inputMode="decimal" min="0" placeholder={isAr ? 'المبلغ (دج)' : 'Montant'} value={moneyAmt}
                onChange={e => setMoneyAmt(e.target.value)} className="text-lg font-bold" data-testid="costs-money-amount" />
              <Input placeholder={isAr ? 'ملاحظة (اختياري)' : 'Note'} value={moneyNotes} onChange={e => setMoneyNotes(e.target.value)} data-testid="costs-money-notes" />
              <Button onClick={submitMoney} disabled={busy} className="w-full font-bold" data-testid="costs-money-submit">
                {moneyOpen?.kind === 'advance' ? (isAr ? 'تسجيل السلفة' : 'Enregistrer') : (isAr ? 'تسديد الحقوق' : 'Enregistrer')}
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* QR رصيد العامل */}
        <Dialog open={!!qr} onOpenChange={(o) => !o && setQr(null)}>
          <DialogContent dir="rtl" className="text-center" data-testid="costs-qr-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2 justify-center">
                <QrCode className="h-4 w-4" />{isAr ? `رابط الرصيد — ${qr?.worker?.name || ''}` : 'QR'}
              </DialogTitle>
            </DialogHeader>
            {qr && (
              <div className="space-y-3">
                {qr.url ? (
                  <div className="inline-block rounded-xl border bg-white p-4" data-testid="costs-qr-code">
                    <QRCodeSVG value={qr.url} size={180} level="M" includeMargin />
                  </div>
                ) : <div className="py-8 text-muted-foreground text-sm">…</div>}
                {qr.url && <p className="text-[10px] text-muted-foreground break-all" dir="ltr">{qr.url}</p>}
                <Button variant="outline" size="sm" onClick={() => copyText(qr.url)} disabled={!qr.url} data-testid="costs-qr-copy">
                  <Copy className="h-3.5 w-3.5 ml-1" />{isAr ? 'نسخ الرابط' : 'Copier'}
                </Button>
              </div>
            )}
          </DialogContent>
        </Dialog>

        {/* مصروف سريع */}
        <Dialog open={expOpen} onOpenChange={setExpOpen}>
          <DialogContent dir="rtl" data-testid="costs-exp-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2"><Plus className="h-4 w-4" />{isAr ? 'مصروف سريع' : 'Depense'}</DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <Input placeholder={isAr ? 'العنوان — مثال: غاز، خبز، نقل' : 'Titre'} value={expTitle} onChange={e => setExpTitle(e.target.value)} data-testid="costs-exp-title" />
              <Input type="number" inputMode="decimal" min="0" placeholder={isAr ? 'المبلغ (دج)' : 'Montant'} value={expAmt} onChange={e => setExpAmt(e.target.value)} data-testid="costs-exp-amount" />
              <Button onClick={quickExpense} disabled={busy} className="w-full font-bold" data-testid="costs-exp-submit">{isAr ? 'تسجيل' : 'Ajouter'}</Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* طلبات التوظيف */}
        <Dialog open={appsOpen} onOpenChange={setAppsOpen}>
          <DialogContent dir="rtl" className="max-w-2xl max-h-[85vh] overflow-y-auto" data-testid="costs-apps-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2"><Briefcase className="h-4 w-4" />{isAr ? 'طلبات التوظيف الواردة' : 'Candidatures'}
                <span className="mr-auto inline-flex items-center gap-1 text-[11px] font-normal text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-full px-2 py-0.5" data-testid="costs-apps-live-indicator">
                  <span className="h-2 w-2 rounded-full bg-emerald-500 animate-pulse" />{isAr ? 'مباشر — يتحدّث تلقائياً' : 'En direct'}
                </span>
              </DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              {jobsUrl && (
                <div className="rounded-xl border bg-emerald-50/60 p-3 space-y-2" data-testid="costs-jobs-url-box">
                  <p className="text-xs font-bold text-emerald-800">{isAr ? 'رابط إعلان التوظيف العام (يعمل بدون تسجيل دخول — انسخه وانشره):' : 'Lien public de recrutement :'}</p>
                  <div className="flex items-center gap-2 flex-wrap">
                    <Input readOnly value={jobsUrl} dir="ltr" onFocus={e => e.target.select()} className="flex-1 min-w-[220px] bg-white font-mono text-xs h-9" data-testid="costs-jobs-url-input" />
                    <Button size="sm" onClick={() => copyText(jobsUrl)} data-testid="costs-jobs-copy-2"><Copy className="h-3.5 w-3.5 ml-1" />{isAr ? 'نسخ' : 'Copier'}</Button>
                    <a href={jobsUrl} target="_blank" rel="noopener noreferrer" className="text-xs font-bold text-primary underline px-2">{isAr ? 'معاينة' : 'Aperçu'}</a>
                  </div>
                </div>
              )}
              <div className="flex items-center gap-1 flex-wrap">
                {['all', ...Object.keys(STATUS_AR)].map(s => (
                  <button key={s} onClick={() => setAppFilter(s)} data-testid={`costs-apps-filter-${s}`}
                    className={`px-2.5 py-1 rounded-full text-[11px] font-bold border ${appFilter === s ? 'bg-primary text-primary-foreground border-primary' : 'bg-background'}`}>
                    {s === 'all' ? (isAr ? 'الكل' : 'Tous') : STATUS_AR[s]}
                    {s !== 'all' && apps?.counts?.[s] ? ` (${apps.counts[s]})` : ''}
                  </button>
                ))}
              </div>
              <div className="rounded-xl border bg-muted/30 p-2.5 space-y-2" data-testid="costs-apps-pos-filter-box">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <label className="text-xs font-bold">{isAr ? 'الفلترة حسب نوع العمل (حسب الأعمال المتوفرة لديك):' : 'Filtrer par type de travail'}</label>
                  <span className="text-[11px] font-bold text-muted-foreground" data-testid="costs-apps-shown-count">
                    {isAr ? `المعروض: ${filteredApps.length} من ${(apps?.items || []).length}` : `${filteredApps.length}/${(apps?.items || []).length}`}
                  </span>
                </div>
                <select value={appPosFilter} onChange={e => setAppPosFilter(e.target.value)} data-testid="costs-apps-pos-filter"
                  className="w-full rounded-lg border border-input bg-background px-3 py-2 text-xs font-bold text-foreground">
                  <option value="all">{isAr ? `كل الأعمال المتوفرة (${(apps?.items || []).length})` : 'Tous les métiers'}</option>
                  {allAppPositions.map(p => (
                    <option key={p} value={p}>{p} ({posCounts[p] || 0})</option>
                  ))}
                  {(apps?.items || []).some(a => !(a.position || '').trim()) && (
                    <option value="__none">{isAr ? 'بلا مهنة محددة' : 'Sans poste'}</option>
                  )}
                </select>
                {allAppPositions.length > 0 && (
                  <div className="flex items-center gap-1 flex-wrap" data-testid="costs-apps-pos-chips">
                    <button type="button" onClick={() => setAppPosFilter('all')} data-testid="costs-apps-pos-chip-all"
                      className={`px-2 py-0.5 rounded-full text-[10px] font-bold border ${appPosFilter === 'all' ? 'bg-emerald-700 text-white border-emerald-700' : 'bg-background text-foreground'}`}>
                      {isAr ? 'كل المهن' : 'Tous'}
                    </button>
                    {allAppPositions.map(p => (
                      <button key={p} type="button" onClick={() => setAppPosFilter(appPosFilter === p ? 'all' : p)} data-testid={`costs-apps-pos-chip-${p}`}
                        className={`px-2 py-0.5 rounded-full text-[10px] font-bold border ${appPosFilter === p ? 'bg-emerald-700 text-white border-emerald-700' : 'bg-white text-stone-900 border-stone-300'}`}>
                        {p} ({posCounts[p] || 0})
                      </button>
                    ))}
                  </div>
                )}
              </div>
              {filteredApps.length === 0 && (
                <p className="text-center text-xs text-muted-foreground py-6" data-testid="costs-apps-empty">
                  {isAr ? 'لا طلبات — انشر رابط التوظيف على مواقع التواصل ليصلك المتقدمون هنا' : 'Aucune candidature'}
                </p>
              )}
              {filteredApps.map(a => (
                <div key={a.id} className="rounded-lg border p-2.5 text-sm space-y-1" data-testid={`costs-app-${a.id}`}>
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div className="font-bold">{a.name} {a.age ? <span className="text-xs font-normal text-muted-foreground">({a.age} سنة)</span> : ''}</div>
                    <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${a.status === 'new' ? 'bg-blue-100 text-blue-700' : a.status === 'hired' ? 'bg-emerald-100 text-emerald-700' : a.status === 'rejected' ? 'bg-red-100 text-red-700' : 'bg-amber-100 text-amber-700'}`}>
                      {STATUS_AR[a.status] || a.status}
                    </span>
                  </div>
                  <div className="text-xs text-muted-foreground flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span dir="ltr">{a.phone}</span>
                    {a.position && <span>· {a.position}</span>}
                    {a.marital_status && (
                      <span className="px-1.5 py-0.5 rounded bg-stone-100 text-stone-800 font-bold" data-testid={`costs-app-marital-${a.id}`}>
                        {a.marital_status}
                      </span>
                    )}
                    <span dir="ltr">· {(a.created_at || '').replace('T', ' ').slice(0, 16)}</span>
                  </div>
                  {a.photo && (
                    <button type="button" onClick={() => setPhotoView(a)} className="flex items-center gap-2 text-xs text-emerald-700 font-bold pt-0.5" data-testid={`costs-app-photo-btn-${a.id}`}>
                      <img src={a.photo} alt={a.name} className="h-14 w-14 rounded-lg object-cover border" data-testid={`costs-app-photo-${a.id}`} />
                      <span>{isAr ? 'اضغط لتكبير صورة المتقدم' : 'Agrandir la photo'}</span>
                    </button>
                  )}
                  {a.experience && <div className="text-xs">{isAr ? 'الخبرة: ' : ''}{a.experience}</div>}
                  {a.notes && <div className="text-xs text-muted-foreground">{a.notes}</div>}
                  <div className="flex items-center gap-1 pt-1">
                    {Object.keys(STATUS_AR).filter(s => s !== a.status).map(s => (
                      <Button key={s} variant="outline" size="sm" className="h-7 px-2 text-[11px]"
                        onClick={() => setAppStatus(a, s)} data-testid={`costs-app-${a.id}-${s}`}>
                        {STATUS_AR[s]}
                      </Button>
                    ))}
                    <Button variant="ghost" size="sm" className="h-7 px-2 text-muted-foreground" onClick={() => delApp(a)} data-testid={`costs-app-${a.id}-del`}>
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          </DialogContent>
        </Dialog>
        <Dialog open={!!photoView} onOpenChange={(o) => !o && setPhotoView(null)}>
          <DialogContent dir="rtl" className="max-w-md" data-testid="costs-app-photo-modal">
            <DialogHeader>
              <DialogTitle>{photoView?.name || ''}{photoView?.position ? ` — ${photoView.position}` : ''}</DialogTitle>
            </DialogHeader>
            {photoView?.photo && <img src={photoView.photo} alt={photoView.name} className="w-full max-h-[65vh] object-contain rounded-xl border" />}
            <Button variant="outline" onClick={() => setPhotoView(null)} data-testid="costs-app-photo-close">{isAr ? 'إغلاق' : 'Fermer'}</Button>
          </DialogContent>
        </Dialog>
      </div>
    </Layout>
  );
}
