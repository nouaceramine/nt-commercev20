// p597: برنامج العمال — إضافة عمال، أجرة يومية لكل عامل، حضور/غياب يومي،
// سلف، تسديد مستحقات، وأرصدة متحدثة تلقائيًا. أجور الحاضرين تُخصم من صافي
// اليوم في لوحة العمليات اليومية (backend daily-ops).
import { useState, useEffect, useCallback, useMemo } from 'react';
import apiClient from '../lib/apiClient';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { Layout } from '../components/Layout';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../components/ui/dialog';
import {
  Users, Plus, RefreshCw, Wallet, CalendarDays, Banknote,
  Archive, NotebookText, TrendingUp, UserCheck, UserX, HandCoins,
  QrCode, Pencil, Copy, RotateCcw
} from 'lucide-react';
import { QRCodeSVG } from 'qrcode.react';
import { toast } from 'sonner';

const fmt = (n) => (Number(n) || 0).toLocaleString('fr-FR');
// p666: أسماء الأيام بصيغة JS (0=الأحد … 6=السبت) — نفس عقد الخلفية
const DAY_AR = ['الأحد', 'الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت'];

export default function WorkersPage({ embedded = false }) {
  const PageWrapper = embedded ? 'div' : Layout;
  const { language } = useLanguage();
  const isAr = language === 'ar';
  const today = new Date().toISOString().slice(0, 10);

  const [workers, setWorkers] = useState([]);
  const [attDate, setAttDate] = useState(today);
  const [att, setAtt] = useState({});          // worker_id -> present (للتاريخ المحدد)
  const [boxId, setBoxId] = useState('');
  const [busy, setBusy] = useState(false);

  // نموذج إضافة عامل
  const [addOpen, setAddOpen] = useState(false);
  const [nwName, setNwName] = useState('');
  const [nwWage, setNwWage] = useState('');
  const [nwRole, setNwRole] = useState('');
  const [nwPhone, setNwPhone] = useState('');
  // p666: فترة الأجر + الدوام
  const [nwPeriod, setNwPeriod] = useState('daily');
  const [nwStart, setNwStart] = useState('');
  const [nwEnd, setNwEnd] = useState('');
  const [nwDays, setNwDays] = useState([]);

  // p666: نموذج تعديل عامل (null = مغلق)
  const [editW, setEditW] = useState(null);

  // p666: نافذة QR رصيد العامل
  const [qr, setQr] = useState(null); // {worker, url}

  // سلفة / تسديد
  const [moneyOpen, setMoneyOpen] = useState(null); // {kind:'advance'|'payout', worker}
  const [moneyAmt, setMoneyAmt] = useState('');
  const [moneyNotes, setMoneyNotes] = useState('');

  // كشف حساب
  const [ledger, setLedger] = useState(null); // {worker, rows, fin}

  const fetchAll = useCallback(async () => {
    try {
      const [w, a, b] = await Promise.all([
        apiClient.get('/restaurant/workers'),
        apiClient.get(`/restaurant/workers-attendance?date=${attDate}`).catch(() => ({ data: { items: [] } })),
        apiClient.get('/cash-boxes').catch(() => ({ data: [] })),
      ]);
      setWorkers(w.data?.workers || []);
      const m = {};
      (a.data?.items || []).forEach(it => { m[it.id] = !!it.present; });
      setAtt(m);
      const boxes = Array.isArray(b.data) ? b.data : (b.data?.items || []);
      setBoxId(prev => prev || (boxes[0]?.id || ''));
    } catch (_e) { /* صامت */ }
  }, [attDate]);

  useEffect(() => { fetchAll(); }, [fetchAll]);

  const activeWorkers = useMemo(() => workers.filter(w => w.active !== false), [workers]);
  const presentList = useMemo(() => activeWorkers.filter(w => att[w.id]), [activeWorkers, att]);
  const wagesToday = useMemo(() => presentList.reduce((a, w) => a + (Number(w.daily_wage) || 0), 0), [presentList]);
  const totalBalance = useMemo(() => activeWorkers.reduce((a, w) => a + (Number(w.balance) || 0), 0), [activeWorkers]);

  const addWorker = async () => {
    if (!nwName.trim()) { toast.error(isAr ? 'أدخل اسم العامل' : 'Nom requis'); return; }
    const wage = Number(nwWage);
    if (!wage || wage <= 0) { toast.error(isAr ? 'أدخل أجرًا صحيحًا' : 'Salaire invalide'); return; }
    setBusy(true);
    try {
      await apiClient.post('/restaurant/workers', {
        name: nwName.trim(), wage_amount: wage, wage_period: nwPeriod,
        role: nwRole.trim(), phone: nwPhone.trim(),
        work_start: nwStart, work_end: nwEnd, work_days: nwDays,
      });
      toast.success(isAr ? 'أُضيف العامل' : 'Employe ajoute');
      setAddOpen(false); setNwName(''); setNwWage(''); setNwRole(''); setNwPhone('');
      setNwPeriod('daily'); setNwStart(''); setNwEnd(''); setNwDays([]);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setBusy(false); }
  };

  // p666: تعديل عامل — يفتح النموذج محمَّلًا ببياناته الحالية
  const openEdit = (w) => setEditW({
    id: w.id, name: w.name || '', role: w.role || '', phone: w.phone || '',
    wage_amount: String(w.wage_amount ?? w.daily_wage ?? ''),
    wage_period: w.wage_period || 'daily',
    work_start: w.work_start || '', work_end: w.work_end || '',
    work_days: Array.isArray(w.work_days) ? w.work_days : [],
    active: w.active !== false,
  });

  const saveEdit = async () => {
    const wage = Number(editW.wage_amount);
    if (!editW.name.trim()) { toast.error(isAr ? 'أدخل اسم العامل' : 'Nom requis'); return; }
    if (!wage || wage <= 0) { toast.error(isAr ? 'أدخل أجرًا صحيحًا' : 'Salaire invalide'); return; }
    setBusy(true);
    try {
      await apiClient.put(`/restaurant/workers/${editW.id}`, {
        name: editW.name.trim(), role: editW.role.trim(), phone: editW.phone.trim(),
        wage_amount: wage, wage_period: editW.wage_period,
        work_start: editW.work_start, work_end: editW.work_end,
        work_days: editW.work_days, active: editW.active,
      });
      toast.success(isAr ? 'حُفظت التعديلات' : 'Modifications enregistrees');
      setEditW(null);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setBusy(false); }
  };

  // p666: رابط QR لرصيد العامل — يُجلب الرمز من الخلفية ويُبنى الرابط محليًا
  const openQr = async (w) => {
    setQr({ worker: w, url: '' });
    try {
      const r = await apiClient.get(`/restaurant/workers/${w.id}/qr`);
      setQr({ worker: w, url: `${window.location.origin}${r.data?.portal_path || ''}` });
    } catch (e) { toast.error(errText(e)); setQr(null); }
  };

  const regenQr = async () => {
    if (!qr?.worker) return;
    if (!window.confirm(isAr ? 'تدوير الرابط يُبطل كل نسخ QR السابقة — متابعة؟' : 'Regenerer le lien ?')) return;
    setBusy(true);
    try {
      const r = await apiClient.post(`/restaurant/workers/${qr.worker.id}/qr/regenerate`);
      setQr({ worker: qr.worker, url: `${window.location.origin}${r.data?.portal_path || ''}` });
      toast.success(isAr ? 'دُوّر الرابط' : 'Lien regenere');
    } catch (e) { toast.error(errText(e)); }
    finally { setBusy(false); }
  };

  const copyQr = async () => {
    try { await navigator.clipboard.writeText(qr.url); toast.success(isAr ? 'نُسخ الرابط' : 'Lien copie'); }
    catch (_e) { toast.error(isAr ? 'تعذّر النسخ' : 'Copie impossible'); }
  };

  const toggleAtt = async (w) => {
    const val = !att[w.id];
    setAtt(prev => ({ ...prev, [w.id]: val }));
    try {
      await apiClient.post(`/restaurant/workers/${w.id}/attendance`, { date: attDate, present: val });
    } catch (e) {
      setAtt(prev => ({ ...prev, [w.id]: !val }));
      toast.error(errText(e));
      return;
    }
    fetchAll();
  };

  const openMoney = (kind, w) => {
    setMoneyOpen({ kind, worker: w });
    setMoneyAmt(kind === 'payout' && w.balance > 0 ? String(w.balance) : '');
    setMoneyNotes('');
  };

  const submitMoney = async () => {
    const amt = Number(moneyAmt);
    if (!amt || amt <= 0) { toast.error(isAr ? 'أدخل مبلغاً صحيحاً' : 'Montant invalide'); return; }
    const { kind, worker } = moneyOpen;
    setBusy(true);
    try {
      // 1) مصروف حقيقي من الصندوق — يدخل في اليومية وكشف الصندوق
      const expRes = await apiClient.post('/expenses', {
        title: `${kind === 'advance' ? (isAr ? 'سلفة' : 'Avance') : (isAr ? 'تسديد مستحقات' : 'Paiement dues')} — ${worker.name}`,
        category: kind === 'advance' ? 'سلف عمال' : 'أجور عمال',
        amount: amt,
        payment_method: boxId || '',
        notes: moneyNotes.trim(),
      });
      const expenseId = expRes.data?.id || null;
      // 2) تسجيل الحركة في ملف العامل
      await apiClient.post(`/restaurant/workers/${worker.id}/${kind}`, {
        amount: amt, expense_id: expenseId, notes: moneyNotes.trim(), date: attDate,
      });
      toast.success(kind === 'advance' ? (isAr ? 'سُجّلت السلفة' : 'Avance enregistree') : (isAr ? 'سُجّل التسديد' : 'Paiement enregistre'));
      setMoneyOpen(null);
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setBusy(false); }
  };

  const archive = async (w) => {
    if (!window.confirm(isAr ? `أرشفة العامل «${w.name}»؟` : `Archiver ${w.name} ?`)) return;
    try {
      await apiClient.delete(`/restaurant/workers/${w.id}`);
      toast.success(isAr ? 'أُرشف العامل' : 'Employe archive');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const openLedger = async (w) => {
    try {
      const r = await apiClient.get(`/restaurant/workers/${w.id}/ledger`);
      setLedger(r.data);
    } catch (e) { toast.error(errText(e)); }
  };

  const kindLabel = (k) => k === 'attendance' ? (isAr ? 'حضور' : 'Presence') : k === 'advance' ? (isAr ? 'سلفة' : 'Avance') : (isAr ? 'تسديد' : 'Paiement');

  // p666
  const periodLabel = (p) => p === 'monthly' ? (isAr ? 'شهري' : 'Mensuel') : p === 'weekly' ? (isAr ? 'أسبوعي' : 'Hebdo') : (isAr ? 'يومي' : 'Journalier');
  const scheduleLabel = (w) => (w.work_start && w.work_end) ? `${w.work_start} – ${w.work_end}` : '';
  const fmtTime = (t) => (t || '').replace('T', ' ').slice(0, 16);
  const toggleDay = (days, d) => days.includes(d) ? days.filter(x => x !== d) : [...days, d].sort((a, b) => a - b);
  const dayChips = (days, setDays, testid) => (
    <div className="flex flex-wrap gap-1" data-testid={testid}>
      {DAY_AR.map((d, i) => (
        <button key={i} type="button" onClick={() => setDays(toggleDay(days, i))}
          data-testid={`${testid}-day-${i}`}
          className={`px-2 py-1 rounded-full text-[11px] font-bold border ${days.includes(i) ? 'bg-primary text-primary-foreground border-primary' : 'bg-background'}`}>
          {d}
        </button>
      ))}
    </div>
  );

  return (
    <PageWrapper>
      <div className="space-y-3" dir="rtl">
        {/* الترويسة */}
        <div className="flex items-center justify-between flex-wrap gap-2">
          <h1 className="text-xl font-black flex items-center gap-2">
            <Users className="h-5 w-5" />{isAr ? 'العمال والأجور اليومية' : 'Employes & salaires'}
          </h1>
          <div className="flex items-center gap-2">
            <Input type="date" value={attDate} onChange={e => setAttDate(e.target.value)} className="h-10 w-40" data-testid="workers-date" />
            <Button variant="outline" size="sm" onClick={fetchAll} data-testid="workers-refresh"><RefreshCw className="h-4 w-4" /></Button>
            <Button onClick={() => setAddOpen(true)} className="gap-1" data-testid="workers-add-open">
              <Plus className="h-4 w-4" />{isAr ? 'إضافة عامل' : 'Ajouter'}
            </Button>
          </div>
        </div>

        {/* بطاقات الملخص */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-2">
          <div className="rounded-xl border p-3 text-center" data-testid="workers-card-count">
            <Users className="h-4 w-4 mx-auto text-primary" />
            <div className="text-[11px] text-muted-foreground mt-1">{isAr ? 'العمال النشطون' : 'Employes'}</div>
            <div className="text-lg font-black">{activeWorkers.length}</div>
          </div>
          <div className="rounded-xl border p-3 text-center" data-testid="workers-card-present">
            <UserCheck className="h-4 w-4 mx-auto text-emerald-600" />
            <div className="text-[11px] text-muted-foreground mt-1">{isAr ? 'حاضرون في هذا التاريخ' : 'Presents'}</div>
            <div className="text-lg font-black text-emerald-600">{presentList.length} / {activeWorkers.length}</div>
          </div>
          <div className="rounded-xl border p-3 text-center" data-testid="workers-card-wages">
            <Wallet className="h-4 w-4 mx-auto text-orange-500" />
            <div className="text-[11px] text-muted-foreground mt-1">{isAr ? 'أجور الحاضرين (تُخصم من صافي اليوم)' : 'Salaires du jour'}</div>
            <div className="text-lg font-black text-orange-600">{fmt(wagesToday)} دج</div>
          </div>
          <div className="rounded-xl border p-3 text-center" data-testid="workers-card-balance">
            <TrendingUp className="h-4 w-4 mx-auto text-red-500" />
            <div className="text-[11px] text-muted-foreground mt-1">{isAr ? 'إجمالي المستحقات للعمال' : 'Total dues'}</div>
            <div className="text-lg font-black text-red-600">{fmt(totalBalance)} دج</div>
          </div>
        </div>

        {/* جدول العمال */}
        <div className="rounded-xl border overflow-hidden" data-testid="workers-table">
          <div className="grid grid-cols-12 bg-muted/60 px-3 py-2 text-[11px] font-bold text-muted-foreground">
            <div className="col-span-3">{isAr ? 'العامل' : 'Employe'}</div>
            <div className="col-span-1 text-center">{isAr ? 'الأجرة' : 'Salaire'}</div>
            <div className="col-span-2 text-center">{isAr ? 'حضور هذا التاريخ' : 'Presence'}</div>
            <div className="col-span-1 text-center">{isAr ? 'أيام' : 'Jours'}</div>
            <div className="col-span-1 text-center">{isAr ? 'متراكم' : 'Cumule'}</div>
            <div className="col-span-1 text-center">{isAr ? 'سلف' : 'Avances'}</div>
            <div className="col-span-1 text-center">{isAr ? 'الرصيد' : 'Solde'}</div>
            <div className="col-span-2 text-center">{isAr ? 'إجراءات' : 'Actions'}</div>
          </div>
          {activeWorkers.length === 0 ? (
            <p className="text-center text-muted-foreground py-8 text-sm" data-testid="workers-empty">
              {isAr ? 'لا عمال بعد — اضغط «إضافة عامل» للبدء' : 'Aucun employe'}
            </p>
          ) : activeWorkers.map(w => (
            <div key={w.id} className="grid grid-cols-12 items-center px-3 py-2 border-t text-sm" data-testid={`worker-row-${w.id}`}>
              <div className="col-span-3 min-w-0">
                <div className="font-bold truncate">{w.name}</div>
                {w.role && <div className="text-[10px] text-muted-foreground truncate">{w.role}</div>}
                {/* p666: الدوام + أيام العمل */}
                <div className="text-[10px] text-muted-foreground truncate">
                  {scheduleLabel(w) && <span dir="ltr">{scheduleLabel(w)}</span>}
                  {Array.isArray(w.work_days) && w.work_days.length > 0 && (
                    <span> · {w.work_days.map(d => DAY_AR[d]).join('، ')}</span>
                  )}
                </div>
              </div>
              <div className="col-span-1 text-center font-bold">
                {fmt(w.daily_wage)}
                {/* p666: أجر الفترة الأصلي تحت المعدل اليومي */}
                {w.wage_period && w.wage_period !== 'daily' && (
                  <div className="text-[9px] font-normal text-muted-foreground">{fmt(w.wage_amount ?? 0)} / {periodLabel(w.wage_period)}</div>
                )}
              </div>
              <div className="col-span-2 text-center">
                <button onClick={() => toggleAtt(w)} data-testid={`worker-att-${w.id}`}
                  className={`inline-flex items-center gap-1 px-3 py-1.5 rounded-full text-xs font-bold border ${att[w.id] ? 'bg-emerald-600 text-white border-emerald-600' : 'bg-background'}`}>
                  {att[w.id] ? <UserCheck className="h-3.5 w-3.5" /> : <UserX className="h-3.5 w-3.5 text-muted-foreground" />}
                  {att[w.id] ? (isAr ? 'حاضر' : 'Present') : (isAr ? 'غائب' : 'Absent')}
                </button>
              </div>
              <div className="col-span-1 text-center">{w.present_days || 0}</div>
              <div className="col-span-1 text-center">{fmt(w.wages_accrued || 0)}</div>
              <div className="col-span-1 text-center text-orange-600 font-semibold">{fmt(w.advances_total || 0)}</div>
              <div className={`col-span-1 text-center font-black ${(w.balance || 0) > 0 ? 'text-red-600' : 'text-emerald-600'}`}>{fmt(w.balance || 0)}</div>
              <div className="col-span-2 flex items-center justify-center gap-1 flex-wrap">
                <Button variant="outline" size="sm" className="h-8 px-2 text-xs" onClick={() => openMoney('advance', w)} data-testid={`worker-advance-${w.id}`}>
                  <HandCoins className="h-3.5 w-3.5 ml-1" />{isAr ? 'سلفة' : 'Avance'}
                </Button>
                <Button variant="outline" size="sm" className="h-8 px-2 text-xs" disabled={(w.balance || 0) <= 0} onClick={() => openMoney('payout', w)} data-testid={`worker-payout-${w.id}`}>
                  <Banknote className="h-3.5 w-3.5 ml-1" />{isAr ? 'تسديد' : 'Payer'}
                </Button>
                <Button variant="ghost" size="sm" className="h-8 px-2" onClick={() => openLedger(w)} data-testid={`worker-ledger-${w.id}`}>
                  <NotebookText className="h-4 w-4" />
                </Button>
                {/* p666: تعديل + QR الرصيد */}
                <Button variant="ghost" size="sm" className="h-8 px-2" onClick={() => openEdit(w)} data-testid={`worker-edit-${w.id}`}>
                  <Pencil className="h-4 w-4" />
                </Button>
                <Button variant="ghost" size="sm" className="h-8 px-2" onClick={() => openQr(w)} data-testid={`worker-qr-${w.id}`}>
                  <QrCode className="h-4 w-4" />
                </Button>
                <Button variant="ghost" size="sm" className="h-8 px-2 text-muted-foreground" onClick={() => archive(w)} data-testid={`worker-archive-${w.id}`}>
                  <Archive className="h-4 w-4" />
                </Button>
              </div>
            </div>
          ))}
        </div>
        <p className="text-[11px] text-muted-foreground">
          {isAr ? 'الرصيد = الأجور المتراكمة (أيام الحضور × الأجرة اليومية) − السلف − التسديدات. أجور حاضري التاريخ تُخصم تلقائيًا من صافي اليوم في لوحة «العمليات اليومية».' : 'Solde = salaires cumules - avances - paiements.'}
        </p>

        {/* إضافة عامل */}
        <Dialog open={addOpen} onOpenChange={setAddOpen}>
          <DialogContent dir="rtl" data-testid="workers-add-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2"><Plus className="h-4 w-4" />{isAr ? 'إضافة عامل' : 'Ajouter un employe'}</DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <Input placeholder={isAr ? 'اسم العامل' : 'Nom'} value={nwName} onChange={e => setNwName(e.target.value)} data-testid="workers-add-name" />
              {/* p666: الأجر + فترته */}
              <div className="grid grid-cols-2 gap-2">
                <Input type="number" inputMode="decimal" min="0" placeholder={isAr ? 'الأجر (دج)' : 'Salaire'} value={nwWage} onChange={e => setNwWage(e.target.value)} data-testid="workers-add-wage" />
                <select value={nwPeriod} onChange={e => setNwPeriod(e.target.value)} data-testid="workers-add-period"
                  className="h-10 rounded-md border bg-background px-3 text-sm">
                  <option value="daily">{isAr ? 'باليوم' : 'Journalier'}</option>
                  <option value="weekly">{isAr ? 'بالأسبوع' : 'Hebdo'}</option>
                  <option value="monthly">{isAr ? 'بالشهر' : 'Mensuel'}</option>
                </select>
              </div>
              {nwPeriod !== 'daily' && Number(nwWage) > 0 && (
                <p className="text-[11px] text-muted-foreground" data-testid="workers-add-rate-preview">
                  {isAr ? `المعدل اليومي الفعّال: ${fmt(nwPeriod === 'weekly' ? Number(nwWage) / 6 : Number(nwWage) / 30)} دج/يوم حضور` : ''}
                </p>
              )}
              <Input placeholder={isAr ? 'المهمة (اختياري) — مثال: صباحي / بيتزاريو / مسائي' : 'Poste'} value={nwRole} onChange={e => setNwRole(e.target.value)} data-testid="workers-add-role" />
              <Input placeholder={isAr ? 'الهاتف (اختياري)' : 'Telephone'} value={nwPhone} onChange={e => setNwPhone(e.target.value)} data-testid="workers-add-phone" />
              {/* p666: الدوام */}
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="text-[11px] text-muted-foreground">{isAr ? 'من الساعة' : 'De'}</label>
                  <Input type="time" value={nwStart} onChange={e => setNwStart(e.target.value)} data-testid="workers-add-start" />
                </div>
                <div>
                  <label className="text-[11px] text-muted-foreground">{isAr ? 'إلى الساعة' : 'A'}</label>
                  <Input type="time" value={nwEnd} onChange={e => setNwEnd(e.target.value)} data-testid="workers-add-end" />
                </div>
              </div>
              <div>
                <label className="text-[11px] text-muted-foreground">{isAr ? 'أيام العمل' : 'Jours de travail'}</label>
                {dayChips(nwDays, setNwDays, 'workers-add-days')}
              </div>
              <Button onClick={addWorker} disabled={busy} className="w-full font-bold" data-testid="workers-add-submit">
                {isAr ? 'إضافة' : 'Ajouter'}
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* p666: تعديل عامل */}
        <Dialog open={!!editW} onOpenChange={(o) => !o && setEditW(null)}>
          <DialogContent dir="rtl" data-testid="workers-edit-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2"><Pencil className="h-4 w-4" />{isAr ? `تعديل — ${editW?.name || ''}` : 'Modifier'}</DialogTitle>
            </DialogHeader>
            {editW && (
              <div className="space-y-3">
                <Input placeholder={isAr ? 'اسم العامل' : 'Nom'} value={editW.name}
                  onChange={e => setEditW({ ...editW, name: e.target.value })} data-testid="workers-edit-name" />
                <div className="grid grid-cols-2 gap-2">
                  <Input type="number" inputMode="decimal" min="0" placeholder={isAr ? 'الأجر (دج)' : 'Salaire'} value={editW.wage_amount}
                    onChange={e => setEditW({ ...editW, wage_amount: e.target.value })} data-testid="workers-edit-wage" />
                  <select value={editW.wage_period} onChange={e => setEditW({ ...editW, wage_period: e.target.value })} data-testid="workers-edit-period"
                    className="h-10 rounded-md border bg-background px-3 text-sm">
                    <option value="daily">{isAr ? 'باليوم' : 'Journalier'}</option>
                    <option value="weekly">{isAr ? 'بالأسبوع' : 'Hebdo'}</option>
                    <option value="monthly">{isAr ? 'بالشهر' : 'Mensuel'}</option>
                  </select>
                </div>
                <Input placeholder={isAr ? 'المهمة' : 'Poste'} value={editW.role}
                  onChange={e => setEditW({ ...editW, role: e.target.value })} data-testid="workers-edit-role" />
                <Input placeholder={isAr ? 'الهاتف' : 'Telephone'} value={editW.phone}
                  onChange={e => setEditW({ ...editW, phone: e.target.value })} data-testid="workers-edit-phone" />
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="text-[11px] text-muted-foreground">{isAr ? 'من الساعة' : 'De'}</label>
                    <Input type="time" value={editW.work_start}
                      onChange={e => setEditW({ ...editW, work_start: e.target.value })} data-testid="workers-edit-start" />
                  </div>
                  <div>
                    <label className="text-[11px] text-muted-foreground">{isAr ? 'إلى الساعة' : 'A'}</label>
                    <Input type="time" value={editW.work_end}
                      onChange={e => setEditW({ ...editW, work_end: e.target.value })} data-testid="workers-edit-end" />
                  </div>
                </div>
                <div>
                  <label className="text-[11px] text-muted-foreground">{isAr ? 'أيام العمل' : 'Jours de travail'}</label>
                  {dayChips(editW.work_days, (d) => setEditW({ ...editW, work_days: d }), 'workers-edit-days')}
                </div>
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={editW.active}
                    onChange={e => setEditW({ ...editW, active: e.target.checked })} data-testid="workers-edit-active" />
                  {isAr ? 'عامل نشط' : 'Actif'}
                </label>
                <Button onClick={saveEdit} disabled={busy} className="w-full font-bold" data-testid="workers-edit-submit">
                  {isAr ? 'حفظ التعديلات' : 'Enregistrer'}
                </Button>
              </div>
            )}
          </DialogContent>
        </Dialog>

        {/* p666: QR رصيد العامل */}
        <Dialog open={!!qr} onOpenChange={(o) => !o && setQr(null)}>
          <DialogContent dir="rtl" className="text-center" data-testid="workers-qr-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2 justify-center">
                <QrCode className="h-4 w-4" />{isAr ? `رابط الرصيد — ${qr?.worker?.name || ''}` : 'QR solde'}
              </DialogTitle>
            </DialogHeader>
            {qr && (
              <div className="space-y-3">
                <p className="text-xs text-muted-foreground">
                  {isAr ? 'يمسح العامل الرمز بهاتفه ليطّلع على رصيده وحركاته — بلا تسجيل دخول.' : 'Le salarie scanne pour voir son solde.'}
                </p>
                {qr.url ? (
                  <div className="inline-block rounded-xl border bg-white p-4" data-testid="workers-qr-code">
                    <QRCodeSVG value={qr.url} size={180} level="M" includeMargin />
                  </div>
                ) : (
                  <div className="py-8 text-muted-foreground text-sm">…</div>
                )}
                {qr.url && (
                  <p className="text-[10px] text-muted-foreground break-all" dir="ltr" data-testid="workers-qr-url">{qr.url}</p>
                )}
                <div className="flex gap-2 justify-center">
                  <Button variant="outline" size="sm" onClick={copyQr} disabled={!qr.url} data-testid="workers-qr-copy">
                    <Copy className="h-3.5 w-3.5 ml-1" />{isAr ? 'نسخ الرابط' : 'Copier'}
                  </Button>
                  <Button variant="outline" size="sm" onClick={regenQr} disabled={busy || !qr.url} data-testid="workers-qr-regen">
                    <RotateCcw className="h-3.5 w-3.5 ml-1" />{isAr ? 'تدوير الرابط' : 'Regenerer'}
                  </Button>
                </div>
              </div>
            )}
          </DialogContent>
        </Dialog>

        {/* سلفة / تسديد */}
        <Dialog open={!!moneyOpen} onOpenChange={(o) => !o && setMoneyOpen(null)}>
          <DialogContent dir="rtl" data-testid="workers-money-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                {moneyOpen?.kind === 'advance' ? <HandCoins className="h-4 w-4" /> : <Banknote className="h-4 w-4" />}
                {moneyOpen?.kind === 'advance'
                  ? (isAr ? `سلفة — ${moneyOpen?.worker?.name || ''}` : `Avance — ${moneyOpen?.worker?.name || ''}`)
                  : (isAr ? `تسديد مستحقات — ${moneyOpen?.worker?.name || ''}` : `Paiement — ${moneyOpen?.worker?.name || ''}`)}
              </DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              {moneyOpen?.kind === 'payout' && (
                <p className="text-xs text-muted-foreground">{isAr ? `الرصيد الحالي: ${fmt(moneyOpen?.worker?.balance || 0)} دج` : `Solde: ${fmt(moneyOpen?.worker?.balance || 0)}`}</p>
              )}
              <Input type="number" inputMode="decimal" min="0" placeholder={isAr ? 'المبلغ (دج)' : 'Montant'} value={moneyAmt}
                onChange={e => setMoneyAmt(e.target.value)} className="text-lg font-bold" data-testid="workers-money-amount" />
              <Input placeholder={isAr ? 'ملاحظة (اختياري)' : 'Note'} value={moneyNotes} onChange={e => setMoneyNotes(e.target.value)} data-testid="workers-money-notes" />
              <p className="text-[11px] text-muted-foreground">
                {isAr ? 'يُخصم المبلغ من الصندوق فورًا ويظهر في مصاريف اليوم.' : 'Le montant est deduit de la caisse.'}
              </p>
              <Button onClick={submitMoney} disabled={busy} className="w-full font-bold" data-testid="workers-money-submit">
                {moneyOpen?.kind === 'advance' ? (isAr ? 'تسجيل السلفة' : 'Enregistrer') : (isAr ? 'تسجيل التسديد' : 'Enregistrer')}
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* كشف حساب العامل */}
        <Dialog open={!!ledger} onOpenChange={(o) => !o && setLedger(null)}>
          <DialogContent dir="rtl" className="max-h-[85vh] overflow-y-auto" data-testid="workers-ledger-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <CalendarDays className="h-4 w-4" />{isAr ? `كشف حساب — ${ledger?.worker?.name || ''}` : `Releve — ${ledger?.worker?.name || ''}`}
              </DialogTitle>
            </DialogHeader>
            {ledger && (
              <div className="space-y-3">
                <div className="grid grid-cols-4 gap-2 text-center text-xs">
                  <div className="rounded-lg border p-2"><div className="text-muted-foreground">{isAr ? 'أيام' : 'Jours'}</div><div className="font-black">{ledger.present_days}</div></div>
                  <div className="rounded-lg border p-2"><div className="text-muted-foreground">{isAr ? 'متراكم' : 'Cumule'}</div><div className="font-black">{fmt(ledger.wages_accrued)}</div></div>
                  <div className="rounded-lg border p-2"><div className="text-muted-foreground">{isAr ? 'سلف' : 'Avances'}</div><div className="font-black text-orange-600">{fmt(ledger.advances_total)}</div></div>
                  <div className="rounded-lg border p-2"><div className="text-muted-foreground">{isAr ? 'الرصيد' : 'Solde'}</div><div className={`font-black ${ledger.balance > 0 ? 'text-red-600' : 'text-emerald-600'}`}>{fmt(ledger.balance)}</div></div>
                </div>
                <div className="space-y-1">
                  {ledger.rows.length === 0 && <p className="text-center text-xs text-muted-foreground py-4">{isAr ? 'لا حركات بعد' : 'Aucune operation'}</p>}
                  {ledger.rows.map((r, i) => (
                    <div key={i} className="flex items-center justify-between border-b last:border-0 py-1.5 text-sm">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${r.kind === 'attendance' ? (r.present ? 'bg-emerald-100 text-emerald-700' : 'bg-muted text-muted-foreground') : r.kind === 'advance' ? 'bg-orange-100 text-orange-700' : 'bg-blue-100 text-blue-700'}`}>
                          {r.kind === 'attendance' ? (r.present ? kindLabel('attendance') : (isAr ? 'غياب' : 'Absence')) : kindLabel(r.kind)}
                        </span>
                        <span className="text-xs text-muted-foreground" dir="ltr">
                          {r.date}{r.time && <span className="opacity-70"> {fmtTime(r.time).slice(11)}</span>}
                        </span>
                        {r.by && <span className="text-[10px] text-muted-foreground">· {r.by}</span>}
                        {r.notes && <span className="text-[10px] text-muted-foreground truncate">{r.notes}</span>}
                      </div>
                      <span className={`font-bold ${r.kind === 'attendance' ? 'text-emerald-600' : 'text-red-600'}`} dir="ltr">
                        {r.kind === 'attendance' ? '+' : '-'}{fmt(r.amount)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </DialogContent>
        </Dialog>
      </div>
    </PageWrapper>
  );
}
