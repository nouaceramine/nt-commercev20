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
  Archive, NotebookText, TrendingUp, UserCheck, UserX, HandCoins
} from 'lucide-react';
import { toast } from 'sonner';

const fmt = (n) => (Number(n) || 0).toLocaleString('fr-FR');

export default function WorkersPage() {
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
    if (!wage || wage <= 0) { toast.error(isAr ? 'أدخل أجرة يومية صحيحة' : 'Salaire invalide'); return; }
    setBusy(true);
    try {
      await apiClient.post('/restaurant/workers', {
        name: nwName.trim(), daily_wage: wage, role: nwRole.trim(), phone: nwPhone.trim(),
      });
      toast.success(isAr ? 'أُضيف العامل' : 'Employe ajoute');
      setAddOpen(false); setNwName(''); setNwWage(''); setNwRole(''); setNwPhone('');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setBusy(false); }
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

  return (
    <Layout>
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
              </div>
              <div className="col-span-1 text-center font-bold">{fmt(w.daily_wage)}</div>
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
              <Input type="number" inputMode="decimal" min="0" placeholder={isAr ? 'الأجرة اليومية (دج)' : 'Salaire journalier'} value={nwWage} onChange={e => setNwWage(e.target.value)} data-testid="workers-add-wage" />
              <Input placeholder={isAr ? 'المهمة (اختياري) — مثال: صباحي / بيتزاريو / مسائي' : 'Poste'} value={nwRole} onChange={e => setNwRole(e.target.value)} data-testid="workers-add-role" />
              <Input placeholder={isAr ? 'الهاتف (اختياري)' : 'Telephone'} value={nwPhone} onChange={e => setNwPhone(e.target.value)} data-testid="workers-add-phone" />
              <Button onClick={addWorker} disabled={busy} className="w-full font-bold" data-testid="workers-add-submit">
                {isAr ? 'إضافة' : 'Ajouter'}
              </Button>
            </div>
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
                        <span className="text-xs text-muted-foreground" dir="ltr">{r.date}</span>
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
    </Layout>
  );
}
