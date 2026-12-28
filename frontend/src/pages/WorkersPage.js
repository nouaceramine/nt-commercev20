// p597: برنامج العمال — إضافة عمال، أجرة يومية لكل عامل، حضور/غياب يومي،
// سلف، تسديد مستحقات، وأرصدة متحدثة تلقائيًا. أجور الحاضرين تُخصم من صافي
// اليوم في لوحة العمليات اليومية (backend daily-ops).
import { useState, useEffect, useCallback, useMemo } from 'react';
import { Link } from 'react-router-dom';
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
  QrCode, Pencil, Copy, RotateCcw, Printer, Trash2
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
  const [ledgerFrom, setLedgerFrom] = useState('');
  const [ledgerTo, setLedgerTo] = useState('');

  // p672: فتح حوار الإضافة تلقائيًا عند القدوم برابط «إضافة عامل للرواتب»
  useEffect(() => {
    try {
      if (new URLSearchParams(window.location.search).get('add') === '1') setAddOpen(true);
    } catch (_e) {}
  }, []);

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
      // p672: عملية ذرّية واحدة في الخادم — المصروف والصندوق ورصيد العامل معًا
      await apiClient.post(`/restaurant/workers/${worker.id}/settle`, {
        kind, amount: amt, payment_method: boxId || 'cash', notes: moneyNotes.trim(), date: attDate,
      });
      toast.success(kind === 'advance'
        ? (isAr ? `سُجّلت السلفة وخُصمت من رصيد ${worker.name}` : 'Avance enregistrée')
        : (isAr ? `سُجّل التسديد وخُصم من مستحقات ${worker.name}` : 'Paiement enregistré'));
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

  const deleteWorker = async (w) => {
    if (!window.confirm(isAr
      ? `حذف نهائي للعامل «${w.name}» من قائمة العمال؟\nسيتم حذف سجل عامل الحضور والسلف الداخلية، مع بقاء المصاريف المالية والمقبوضات المحاسبية المسجّلة سابقًا محفوظة في دفتر الصندوق.`
      : `Supprimer définitivement ${w.name} ?`)) return;
    try {
      await apiClient.delete(`/restaurant/workers/${w.id}/permanent`);
      toast.success(isAr ? `حُذف العامل «${w.name}» نهائيًا` : 'Ouvrier supprimé');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
  };

  const openLedger = async (w) => {
    try {
      setLedgerFrom(''); setLedgerTo('');
      const r = await apiClient.get(`/restaurant/workers/${w.id}/ledger`);
      setLedger(r.data);
    } catch (e) { toast.error(errText(e)); }
  };

  const printLedger = () => {
    if (!ledger) return;
    const w = ledger.worker || {};
    const rowsHtml = filteredLedgerRows.slice().reverse().map(r => {
      const kindTxt = r.kind === 'attendance' ? (r.present ? 'حضور' : 'غياب') : r.sub_kind === 'staff_meal' ? 'وجبة / خصم' : r.kind === 'advance' ? 'سلفة' : 'تسديد مستحقات';
      const dlt = r.delta != null ? r.delta : (r.kind === 'attendance' ? (r.present ? r.amount : 0) : -r.amount);
      return `<tr><td>${r.date || ''}</td><td>${kindTxt}</td><td style="color:${dlt >= 0 ? '#047857' : '#dc2626'}">${dlt >= 0 ? '+' : ''}${fmt(dlt)}</td><td>${fmt(r.balance_after != null ? r.balance_after : 0)}</td><td>${(r.notes || '')}</td></tr>`;
    }).join('');
    const html = `<html dir="rtl"><head><meta charset="utf-8"><title>كشف استحقاق ${w.name || ''}</title>
      <style>body{font-family:Arial,sans-serif;padding:20px;color:#111}h2{margin:0 0 8px}table{width:100%;border-collapse:collapse;margin-top:14px;font-size:13px}th,td{border:1px solid #ddd;padding:6px;text-align:center}th{background:#f3f4f6}.grid{display:flex;gap:10px;margin:12px 0}.box{flex:1;border:1px solid #ccc;padding:8px;border-radius:8px;text-align:center}</style></head><body>
      <h2>كشف استحقاق عامل — ${w.name || ''} (${w.role || ''})</h2>
      <p>الأجر اليومي المحتسب: ${fmt(w.effective_daily_wage || w.daily_wage || ledger.effective_daily_wage)} دج | أيام الحضور: ${ledger.present_days} | تاريخ الطباعة: ${new Date().toLocaleString('ar-DZ')}</p>
      <div class="grid">
        <div class="box">إجمالي الاستحقاق المكتسب<br><b>${fmt(ledger.wages_accrued)} دج</b></div>
        <div class="box">إجمالي السلف<br><b>${fmt(ledger.advances_total)} دج</b></div>
        <div class="box">إجمالي التسديدات<br><b>${fmt(ledger.payouts_total)} دج</b></div>
        <div class="box" style="background:#ecfdf5">المتبقي المستحق له الآن<br><b>${fmt(ledger.balance)} دج</b></div>
      </div>
      <table><thead><tr><th>التاريخ</th><th>العملية</th><th>الحركة</th><th>الرصيد بعد الحركة</th><th>ملاحظة</th></tr></thead><tbody>${rowsHtml}</tbody></table>
      <script>window.onload=()=>{window.print();}</script></body></html>`;
    const win = window.open('', '_blank', 'width=850,height=900');
    if (win) { win.document.open(); win.document.write(html); win.document.close(); }
  };

  const filteredLedgerRows = useMemo(() => {
    if (!ledger?.rows) return [];
    return ledger.rows.filter(r => {
      const d = String(r.date || '').slice(0, 10);
      if (ledgerFrom && d < ledgerFrom) return false;
      if (ledgerTo && d > ledgerTo) return false;
      return true;
    });
  }, [ledger, ledgerFrom, ledgerTo]);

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
          <div>
            <h1 className="text-xl font-black flex items-center gap-2">
              <Users className="h-5 w-5" />{isAr ? 'العمال والأجور اليومية' : 'Employes & salaires'}
            </h1>
            <p className="text-xs text-muted-foreground mt-0.5">
              {isAr ? 'هذه القائمة لحساب الحضور والأجور والمستحقات فقط — لإنشاء حساب دخول للتطبيق استخدم «إدارة المستخدمين».' : 'Suivi des salaires et présences uniquement.'}
            </p>
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            <Link to="/users" className="text-xs font-bold text-primary underline px-2" data-testid="workers-to-users-link">{isAr ? 'حسابات دخول المستخدمين' : 'Utilisateurs'}</Link>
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
            <div className="text-[11px] text-muted-foreground mt-1">{isAr ? 'إجمالي المتبقي المستحق للعمال الآن' : 'Total dues'}</div>
            <div className="text-lg font-black text-red-600">{fmt(totalBalance)} دج</div>
          </div>
        </div>

        {/* شرح مبسّط لمعادلة الاستحقاق */}
        <div className="rounded-xl border bg-primary/5 p-3 text-xs leading-relaxed space-y-1" data-testid="workers-formula-box">
          <p className="font-black text-sm text-primary">{isAr ? 'كيف تعرف كم تدفع لكل عامل؟' : 'Comment calculer le dû ?'}</p>
          <p>{isAr ? '① الاستحقاق المكتسب = عدد أيام الحضور المسجّلة × الأجر اليومي (للشهري: الراتب ÷ 30، وللأسبوعي: ÷ 6).' : ''}</p>
          <p>{isAr ? '② إجمالي ما أخذه سابقًا = كل السلف + كل دفعات التسديد التي سُجّلت له.' : ''}</p>
          <p className="font-bold">{isAr ? '③ المتبقي له الآن = الاستحقاق المكتسب − ما أخذه سابقًا. هذا هو المبلغ الذي تسلّمه اليوم. زر الحاضر/الغائب يخص التاريخ المختار أعلاه فقط.' : ''}</p>
        </div>

        {/* جدول العمال — أعمدة واضحة كاملة المعنى */}
        <div className="rounded-xl border overflow-x-auto" data-testid="workers-table">
          <table className="w-full text-sm min-w-[1020px] border-collapse">
            <thead>
              <tr className="bg-muted/60 text-xs font-bold text-muted-foreground">
                <th className="p-3 text-right">{isAr ? 'العامل والدوام' : 'Employé'}</th>
                <th className="p-3 text-center">{isAr ? 'الأجر اليومي' : 'Taux jour'}</th>
                <th className="p-3 text-center">{isAr ? `حضور ${attDate}` : 'Présence'}</th>
                <th className="p-3 text-center">{isAr ? 'أيام الحضور المسجّلة' : 'Jours présents'}</th>
                <th className="p-3 text-center">{isAr ? 'إجمالي الاستحقاق المكتسب' : 'Gagné'}</th>
                <th className="p-3 text-center">{isAr ? 'ما أخذه سابقًا (سلف + تسديد)' : 'Déjà reçu'}</th>
                <th className="p-3 text-center bg-emerald-50 text-emerald-800">{isAr ? 'المتبقي له الآن (تسلّم له)' : 'Solde à payer'}</th>
                <th className="p-3 text-center">{isAr ? 'إجراءات' : 'Actions'}</th>
              </tr>
            </thead>
            <tbody>
              {activeWorkers.length === 0 ? (
                <tr><td colSpan={8} className="text-center text-muted-foreground py-8 text-sm" data-testid="workers-empty">{isAr ? 'لا عمال بعد — اضغط «إضافة عامل» للبدء' : 'Aucun employe'}</td></tr>
              ) : activeWorkers.map(w => {
                const rate = w.effective_daily_wage != null ? w.effective_daily_wage : w.daily_wage;
                const taken = w.paid_to_worker_total != null ? w.paid_to_worker_total : ((w.advances_total || 0) + (w.payouts_total || 0));
                const bal = Number(w.balance || 0);
                return (
                  <tr key={w.id} className="border-t align-middle hover:bg-muted/20" data-testid={`worker-row-${w.id}`}>
                    <td className="p-3">
                      <div className="font-bold">{w.name}</div>
                      {w.role && <div className="text-[11px] text-muted-foreground">{w.role}</div>}
                      <div className="text-[10px] text-muted-foreground">
                        {scheduleLabel(w) && <span dir="ltr">{scheduleLabel(w)}</span>}
                        {Array.isArray(w.work_days) && w.work_days.length > 0 && <span> · {w.work_days.map(d => DAY_AR[d]).join('، ')}</span>}
                      </div>
                    </td>
                    <td className="p-3 text-center font-bold">
                      <div>{fmt(rate)} <span className="text-[10px] font-normal text-muted-foreground">دج</span></div>
                      {w.wage_period && w.wage_period !== 'daily' && (
                        <div className="text-[10px] font-normal text-muted-foreground">{fmt(w.wage_amount ?? 0)} {periodLabel(w.wage_period)}</div>
                      )}
                    </td>
                    <td className="p-3 text-center">
                      <button onClick={() => toggleAtt(w)} data-testid={`worker-att-${w.id}`}
                        className={`inline-flex items-center gap-1 px-3 py-1.5 rounded-full text-xs font-bold border ${att[w.id] ? 'bg-emerald-600 text-white border-emerald-600' : 'bg-background'}`}>
                        {att[w.id] ? <UserCheck className="h-3.5 w-3.5" /> : <UserX className="h-3.5 w-3.5 text-muted-foreground" />}
                        {att[w.id] ? (isAr ? 'حاضر' : 'Présent') : (isAr ? 'غائب' : 'Absent')}
                      </button>
                    </td>
                    <td className="p-3 text-center font-bold">{w.present_days || 0} <span className="text-[10px] font-normal text-muted-foreground">يوم</span></td>
                    <td className="p-3 text-center font-semibold">{fmt(w.wages_accrued || 0)} <span className="text-[10px] font-normal text-muted-foreground">دج</span></td>
                    <td className="p-3 text-center text-orange-700">
                      <div className="font-semibold">{fmt(taken)}</div>
                      <div className="text-[10px] text-muted-foreground">سلف {fmt(w.advances_total || 0)} · تسديد {fmt(w.payouts_total || 0)}</div>
                      {Number(w.staff_meals_total || 0) > 0 && <div className="text-[10px] text-amber-700">منها وجبات/خصومات {fmt(w.staff_meals_total)}</div>}
                    </td>
                    <td className="p-3 text-center bg-emerald-50/40">
                      <div className={`text-lg font-black ${bal > 0 ? 'text-emerald-700' : bal < 0 ? 'text-red-600' : 'text-muted-foreground'}`} data-testid={`worker-balance-${w.id}`}>
                        {fmt(bal)} <span className="text-xs font-bold">دج</span>
                      </div>
                      {bal < 0 && <div className="text-[10px] text-red-500">{isAr ? 'أخذ سلفًا أكثر من استحقاقه' : 'Avance en excès'}</div>}
                    </td>
                    <td className="p-3">
                      <div className="flex items-center justify-center gap-1 flex-wrap">
                        <Button variant="default" size="sm" className="h-8 px-2.5 text-xs font-bold bg-emerald-600 hover:bg-emerald-700" onClick={() => openMoney('payout', w)} data-testid={`worker-payout-${w.id}`}>
                          <Banknote className="h-3.5 w-3.5 ml-1" />{isAr ? 'تسديد' : 'Payer'}
                        </Button>
                        <Button variant="outline" size="sm" className="h-8 px-2 text-xs" onClick={() => openMoney('advance', w)} data-testid={`worker-advance-${w.id}`}>
                          <HandCoins className="h-3.5 w-3.5 ml-1" />{isAr ? 'سلفة' : 'Avance'}
                        </Button>
                        <Button variant="ghost" size="sm" className="h-8 px-2" onClick={() => openLedger(w)} title={isAr ? 'كشف الاستحقاق المفصّل' : 'Détail'} data-testid={`worker-ledger-${w.id}`}>
                          <NotebookText className="h-4 w-4" />
                        </Button>
                        <Button variant="ghost" size="sm" className="h-8 px-2" onClick={() => openEdit(w)} title={isAr ? 'تعديل العامل' : 'Modifier'} data-testid={`worker-edit-${w.id}`}>
                          <Pencil className="h-4 w-4" />
                        </Button>
                        <Button variant="ghost" size="sm" className="h-8 px-2" onClick={() => openQr(w)} title={isAr ? 'رابط/QR رصيد العامل' : 'QR solde'} data-testid={`worker-qr-${w.id}`}>
                          <QrCode className="h-4 w-4" />
                        </Button>
                        <Button variant="ghost" size="sm" className="h-8 px-2 text-muted-foreground" onClick={() => archive(w)} title={isAr ? 'أرشفة (إخفاء من القائمة النشطة)' : 'Archiver'} data-testid={`worker-archive-${w.id}`}>
                          <Archive className="h-4 w-4" />
                        </Button>
                        <Button variant="outline" size="sm" className="h-8 px-2 text-xs text-red-600 border-red-200 hover:bg-red-50 hover:text-red-700" onClick={() => deleteWorker(w)} title={isAr ? 'حذف نهائي للعامل من القائمة' : 'Supprimer'} data-testid={`worker-delete-${w.id}`}>
                          <Trash2 className="h-3.5 w-3.5 ml-1" />{isAr ? 'حذف' : 'Suppr.'}
                        </Button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="text-[11px] text-muted-foreground">
          {isAr ? 'ملاحظة: الأجر المستحق يُحسب فقط للأيام التي سجّلت فيها حضور العامل (الحاضر). سجّل حضور العمال يوميًا حتى يكون «المتبقي له الآن» دقيقًا عند تقديم مستحقاتهم.' : ''}
        </p>

        {/* إضافة عامل */}
        <Dialog open={addOpen} onOpenChange={setAddOpen}>
          <DialogContent dir="rtl" data-testid="workers-add-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2"><Plus className="h-4 w-4" />{isAr ? 'إضافة عامل (للأجور والحضور)' : 'Ajouter un employé'}</DialogTitle>
            </DialogHeader>
            <div className="space-y-3">
              <p className="text-xs rounded-lg bg-muted/50 p-2.5 text-muted-foreground">
                {isAr ? 'سيُضاف هذا العامل لكشف الحضور والأجور فقط ولا يحصل على كلمة مرور. لإنشاء حساب دخول له في التطبيق اضغط «حسابات دخول المستخدمين» بجانب الصفحة.' : ''}
              </p>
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
              {moneyOpen?.worker && (() => {
                const curBal = Number(moneyOpen.worker.balance || 0);
                const amtN = Number(moneyAmt) || 0;
                const afterBal = curBal - amtN;
                return (
                  <div className="rounded-xl border p-3 bg-muted/30 space-y-1.5 text-xs" data-testid="workers-money-preview">
                    <div className="flex justify-between"><span>المتبقي المستحق له حاليًا:</span><b>{fmt(curBal)} دج</b></div>
                    <div className="flex justify-between text-orange-700"><span>{moneyOpen.kind === 'advance' ? 'المبلغ الذي سيأخذه الآن كسلفة:' : 'المبلغ الذي ستدفعه له الآن:'}</span><b>− {fmt(amtN)} دج</b></div>
                    <div className="flex justify-between border-t pt-1.5 text-sm">
                      <span>المتبقي له بعد العملية:</span>
                      <b className={afterBal >= 0 ? 'text-emerald-700' : 'text-red-600'} data-testid="workers-money-after">{fmt(afterBal)} دج {afterBal < 0 ? (isAr ? '(دفعة مقدّمة زائدة)' : '') : ''}</b>
                    </div>
                    {moneyOpen.kind === 'payout' && moneyOpen.worker.wage_period === 'monthly' && (
                      <p className="text-[11px] text-muted-foreground">{isAr ? `تذكير: هذا عامل أجره الشهري ${fmt(moneyOpen.worker.wage_amount || 0)} دج — تأكد من تسجيل حضور أيامه قبل اعتماد المبلغ.` : ''}</p>
                    )}
                  </div>
                );
              })()}
              <div>
                <label className="block text-xs font-bold mb-1">{moneyOpen?.kind === 'advance' ? (isAr ? 'مبلغ السلفة المسحوب الآن (دج)' : 'Montant avance') : (isAr ? 'المبلغ المدفوع للعامل الآن (دج)' : 'Montant payé')}</label>
                <Input type="number" min="1" step="any" inputMode="decimal" autoFocus value={moneyAmt} onChange={e => setMoneyAmt(e.target.value)} placeholder="0" className="text-lg font-bold h-11" data-testid="workers-money-amount" />
                {moneyOpen?.kind === 'payout' && moneyOpen?.worker && Number(moneyAmt) > 0 && Number(moneyAmt) !== Number(moneyOpen.worker.balance) && (
                  <button type="button" className="text-[11px] text-emerald-700 underline mt-1" onClick={() => setMoneyAmt(String(moneyOpen.worker.balance))}>
                    {isAr ? `تسديد كامل المستحق (${fmt(moneyOpen.worker.balance)} دج)` : 'Solde complet'}
                  </button>
                )}
              </div>
              <Input placeholder={isAr ? 'ملاحظة (اختياري)' : 'Note'} value={moneyNotes} onChange={e => setMoneyNotes(e.target.value)} data-testid="workers-money-notes" />
              <p className="text-[11px] text-muted-foreground">
                {isAr ? 'يُسجّل كمصروف «سلف عمال / أجور عمال» من الصندوق، ويُخصم فورًا من «المتبقي له الآن» (لا يُحسب مرتين في الربح).' : ''}
              </p>
              <Button onClick={submitMoney} disabled={busy} className="w-full font-bold" data-testid="workers-money-submit">
                {moneyOpen?.kind === 'advance' ? (isAr ? 'تسجيل السلفة' : 'Enregistrer') : (isAr ? 'تسجيل التسديد' : 'Enregistrer')}
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* كشف حساب العامل */}
        <Dialog open={!!ledger} onOpenChange={(o) => !o && setLedger(null)}>
          <DialogContent dir="rtl" className="max-w-3xl max-h-[88vh] overflow-y-auto" data-testid="workers-ledger-dialog">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <CalendarDays className="h-4 w-4" />{isAr ? `كشف حساب — ${ledger?.worker?.name || ''}` : `Releve — ${ledger?.worker?.name || ''}`}
              </DialogTitle>
            </DialogHeader>
            {ledger && (
              <div className="space-y-3" data-testid="workers-ledger-content">
                <div className="rounded-xl bg-muted/40 p-3 text-xs flex flex-wrap gap-x-4 gap-y-1 items-center justify-between">
                  <span>الأجر اليومي المحتسب: <b>{fmt(ledger.worker?.effective_daily_wage ?? ledger.worker?.daily_wage ?? ledger.effective_daily_wage)} دج</b></span>
                  <span>أيام الحضور المسجّلة: <b>{ledger.present_days} يوم</b></span>
                  {ledger.worker?.wage_period && ledger.worker.wage_period !== 'daily' && (
                    <span>الأجر {ledger.worker.wage_period === 'monthly' ? 'الشهري' : 'الأسبوعي'}: <b>{fmt(ledger.worker.wage_amount || 0)} دج</b></span>
                  )}
                </div>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-center">
                  <div className="rounded-xl border p-2.5">
                    <div className="text-[11px] text-muted-foreground">① إجمالي الاستحقاق المكتسب</div>
                    <div className="font-black text-base mt-1 text-emerald-700">{fmt(ledger.wages_accrued)} دج</div>
                  </div>
                  <div className="rounded-xl border p-2.5">
                    <div className="text-[11px] text-muted-foreground">السلف المأخوذة</div>
                    <div className="font-black text-base mt-1 text-orange-600">{fmt(ledger.advances_total)} دج</div>
                  </div>
                  <div className="rounded-xl border p-2.5">
                    <div className="text-[11px] text-muted-foreground">تسديدات سابقة مدفوعة</div>
                    <div className="font-black text-base mt-1 text-blue-700">{fmt(ledger.payouts_total)} دج</div>
                  </div>
                  <div className="rounded-xl border-2 border-emerald-500 bg-emerald-50 p-2.5">
                    <div className="text-[11px] font-bold text-emerald-800">المتبقي المستحق له الآن</div>
                    <div className="font-black text-lg mt-0.5 text-emerald-700" data-testid="workers-ledger-balance">{fmt(ledger.balance)} دج</div>
                  </div>
                </div>
                <p className="text-xs text-muted-foreground">
                  المعادلة: {fmt(ledger.wages_accrued)} (مكتسب) − {fmt(ledger.advances_total || 0)} (سلف) − {fmt(ledger.payouts_total || 0)} (تسديدات سابقة) = <b>{fmt(ledger.balance)} دج</b>
                  {ledger.paid_to_worker_total != null && <span> · إجمالي ما استلمه نقدًا وسلفًا = {fmt(ledger.paid_to_worker_total)} دج</span>}
                </p>
                <div className="flex flex-wrap items-center gap-2 border-t pt-3">
                  <span className="text-xs font-bold text-muted-foreground">فلترة الكشف:</span>
                  <Input type="date" value={ledgerFrom} onChange={e => setLedgerFrom(e.target.value)} className="h-8 w-36 text-xs" data-testid="ledger-from" />
                  <span className="text-xs">إلى</span>
                  <Input type="date" value={ledgerTo} onChange={e => setLedgerTo(e.target.value)} className="h-8 w-36 text-xs" data-testid="ledger-to" />
                  {(ledgerFrom || ledgerTo) && <Button variant="ghost" size="sm" className="h-8 text-xs" onClick={() => { setLedgerFrom(''); setLedgerTo(''); }}>الكل</Button>}
                  <div className="ms-auto flex gap-2">
                    <Button variant="outline" size="sm" onClick={printLedger} data-testid="workers-ledger-print"><Printer className="h-3.5 w-3.5 ml-1" />طباعة الكشف</Button>
                    <Button size="sm" onClick={() => { const w = workers.find(x => x.id === ledger.worker?.id) || ledger.worker; setLedger(null); openMoney('payout', w); }} data-testid="workers-ledger-pay-now">تسديد المستحق الآن</Button>
                  </div>
                </div>
                <div className="border rounded-xl overflow-x-auto max-h-72 overflow-y-auto">
                  <table className="w-full text-xs">
                    <thead className="bg-muted/60 sticky top-0">
                      <tr>
                        <th className="p-2 text-right">التاريخ / الوقت</th>
                        <th className="p-2 text-right">العملية</th>
                        <th className="p-2 text-center">الحركة</th>
                        <th className="p-2 text-center">الرصيد بعد الحركة</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredLedgerRows.length === 0 && <tr><td colSpan={4} className="text-center text-muted-foreground py-4">{isAr ? 'لا حركات في هذه الفترة' : 'Aucune'}</td></tr>}
                      {filteredLedgerRows.map((r, i) => {
                        const lbl = r.kind === 'attendance' ? (r.present ? 'حضور (استحقاق)' : 'غياب') : r.sub_kind === 'staff_meal' ? 'وجبة / خصم' : r.kind === 'advance' ? 'سلفة' : 'تسديد مستحقات';
                        const dlt = r.delta != null ? r.delta : (r.kind === 'attendance' ? (r.present ? r.amount : 0) : -r.amount);
                        return (
                          <tr key={i} className="border-t hover:bg-muted/20">
                            <td className="p-2 whitespace-nowrap" dir="ltr">{r.date}{r.time ? ` ${fmtTime(r.time).slice(11)}` : ''}</td>
                            <td className="p-2">
                              <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${r.kind === 'attendance' ? (r.present ? 'bg-emerald-100 text-emerald-700' : 'bg-muted text-muted-foreground') : r.kind === 'advance' ? 'bg-orange-100 text-orange-700' : 'bg-blue-100 text-blue-700'}`}>{lbl}</span>
                              {r.notes && <span className="text-muted-foreground mr-2">{r.notes}</span>}
                            </td>
                            <td className={`p-2 text-center font-bold ${dlt > 0 ? 'text-emerald-600' : dlt < 0 ? 'text-red-600' : 'text-muted-foreground'}`} dir="ltr">{dlt > 0 ? '+' : ''}{fmt(dlt)}</td>
                            <td className="p-2 text-center font-semibold" dir="ltr">{r.balance_after != null ? fmt(r.balance_after) : '—'}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </DialogContent>
        </Dialog>
      </div>
    </PageWrapper>
  );
}
