// p672: تعديل فاتورة مشتريات كاملة — جلب العملية كاملة من الخادم ثم تعديل البنود والكميات والأسعار والمورد والمدفوع
import { useState, useEffect, useMemo, useCallback, Fragment } from 'react';
import apiClient from '../../lib/apiClient';
import { errText } from '../../lib/errorText';
import { Button } from '../../components/ui/button';
import { Input } from '../../components/ui/input';
import { Label } from '../../components/ui/label';
import { Badge } from '../../components/ui/badge';
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from '../../components/ui/dialog';
import { Plus, Trash2, Minus, Save, Loader2, Search, PackagePlus, AlertTriangle, Package, X } from 'lucide-react';
import { toast } from 'sonner';

const fmt = (n) => (Number(n) || 0).toLocaleString('fr-DZ', { maximumFractionDigits: 2 });
const num = (v) => { const x = Number(String(v ?? '').replace(',', '.')); return Number.isFinite(x) ? x : 0; };
const norm = (s) => String(s || '').toLowerCase().replace(/[أإآ]/g, 'ا').replace(/ة/g, 'ه').replace(/ى/g, 'ي').replace(/\s+/g, ' ').trim();

export default function FullEditPurchaseDialog({ open, purchaseId, onOpenChange, products, suppliers, onSaved, language }) {
  const isAr = language !== 'en';
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [orig, setOrig] = useState(null);
  const [items, setItems] = useState([]);
  const [supplierId, setSupplierId] = useState('');
  const [method, setMethod] = useState('cash');
  const [boxes, setBoxes] = useState([]);
  const [paid, setPaid] = useState('0');
  const [code, setCode] = useState('');
  const [notes, setNotes] = useState('');
  const [errMsg, setErrMsg] = useState('');

  // add-product search
  const [q, setQ] = useState('');
  const [showFinal, setShowFinal] = useState(false);
  // carton helper per row index
  const [packFor, setPackFor] = useState(null); // {idx, packPrice, units}
  // quick create missing ingredient inline
  const [qaOpen, setQaOpen] = useState(false);
  const [qaName, setQaName] = useState('');
  const [qaPrice, setQaPrice] = useState('');
  const [qaFam, setQaFam] = useState('');
  const [fams, setFams] = useState([]);
  const [qaBusy, setQaBusy] = useState(false);

  useEffect(() => {
    apiClient.get('/cash-boxes').then(r => {
      const arr = Array.isArray(r.data) ? r.data : (r.data?.items || []);
      setBoxes(arr);
    }).catch(() => setBoxes([]));
    apiClient.get('/product-families').then(r => {
      const arr = Array.isArray(r.data) ? r.data : [];
      setFams(arr);
      const ep = arr.find(f => (f.name_en || f.name || '') === 'Épicerie');
      if (ep) setQaFam(ep.id);
    }).catch(() => {});
  }, []);

  const loadFull = useCallback(async (pid) => {
    if (!pid) return;
    setLoading(true); setErrMsg(''); setPackFor(null); setQ('');
    try {
      const r = await apiClient.get(`/purchases/${pid}`);
      const d = r.data || {};
      setOrig(d);
      setItems((d.items || []).map(it => ({
        product_id: it.product_id,
        product_name: it.product_name || '',
        quantity: String(it.quantity ?? 1),
        unit_price: String(it.unit_price ?? 0),
        retail_price: it.retail_price ?? null,
        update_product_prices: it.update_product_prices !== false,
      })));
      setSupplierId(d.supplier_id || '');
      setMethod(d.payment_method || 'cash');
      setPaid(String(d.paid_amount ?? 0));
      setCode(d.code || '');
      setNotes(d.notes || '');
    } catch (e) {
      setErrMsg(errText(e) || 'تعذّر جلب الفاتورة كاملة');
      toast.error(errText(e));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => {
    if (open && purchaseId) loadFull(purchaseId);
  }, [open, purchaseId, loadFull]);

  const prodMap = useMemo(() => {
    const m = new Map();
    (products || []).forEach(p => { if (p.id) m.set(p.id, p); });
    return m;
  }, [products]);

  const patchItem = (idx, patch) => {
    setItems(prev => prev.map((it, i) => i === idx ? { ...it, ...patch } : it));
  };
  const removeItem = (idx) => setItems(prev => prev.filter((_, i) => i !== idx));

  const total = useMemo(() => items.reduce((s, it) => s + num(it.quantity) * num(it.unit_price), 0), [items]);
  const paidN = Math.min(Math.max(0, num(paid)), total);
  const remaining = Math.max(0, total - paidN);
  const oldTotal = Number(orig?.total || 0);
  const oldPaid = Number(orig?.paid_amount || 0);

  const filteredToAdd = useMemo(() => {
    if (!q.trim()) return [];
    const query = norm(q);
    return (products || []).filter(p => {
      if (!showFinal && Number(p.retail_price) > 0) return false;
      return norm(p.name_ar).includes(query) || norm(p.name).includes(query) || norm(p.name_en).includes(query)
        || String(p.barcode || '').includes(query) || String(p.article_code || '').toLowerCase().includes(query.toLowerCase());
    }).slice(0, 25);
  }, [q, products, showFinal]);

  const addProductToList = (p) => {
    const existIdx = items.findIndex(it => it.product_id === p.id);
    if (existIdx >= 0) {
      const it = items[existIdx];
      patchItem(existIdx, { quantity: String((num(it.quantity) || 0) + 1) });
      toast.success(isAr ? `زادت كمية «${it.product_name}» بمقدار 1` : 'Quantité +1');
    } else {
      setItems(prev => [...prev, {
        product_id: p.id,
        product_name: p.name_ar || p.name || p.name_en || '',
        quantity: '1',
        unit_price: String(p.purchase_price || 0),
        retail_price: null,
        update_product_prices: true,
      }]);
      toast.success(isAr ? `أُضيف «${p.name_ar || p.name}» إلى الفاتورة` : 'Ajouté');
    }
    setQ('');
  };

  const applyPackCalc = (idx) => {
    if (!packFor) return;
    const packPrice = num(packFor.packPrice);
    const units = num(packFor.units);
    if (packPrice <= 0 || units < 1) { toast.error(isAr ? 'أدخل سعر الكرتون وعدد الوحدات داخله' : 'Valeurs invalides'); return; }
    const cartons = num(items[idx].quantity) || 1;
    const newQty = +(cartons * units).toFixed(3);
    const newUp = +(packPrice / units).toFixed(4);
    patchItem(idx, { quantity: String(newQty), unit_price: String(newUp) });
    setPackFor(null);
    toast.success(isAr ? `حُسبت: ${cartons} كرتون × ${units} = ${newQty} وحدة، وسعر الوحدة ${newUp} دج` : 'Calcul appliqué');
  };

  const qaMatches = useMemo(() => {
    if (!qaName.trim()) return [];
    const n = norm(qaName);
    return (products || []).filter(p => norm(p.name_ar).includes(n) || norm(p.name).includes(n) || norm(p.name_en).includes(n)).slice(0, 6);
  }, [qaName, products]);

  const quickCreate = async () => {
    const name = qaName.trim();
    if (!name) { toast.error(isAr ? 'أدخل اسم المنتج' : 'Nom requis'); return; }
    const exact = (products || []).filter(p => norm(p.name_ar) === norm(name) || norm(p.name) === norm(name) || norm(p.name_en) === norm(name));
    if (exact.length) {
      toast.error(isAr ? `المنتج موجود مسبقًا («${exact[0].name_ar || exact[0].name}») — أُضيف لك من الموجود بدل إنشاء مكرر` : 'Produit déjà existant');
      addProductToList(exact[0]);
      setQaName(''); setQaPrice(''); setQaOpen(false);
      return;
    }
    setQaBusy(true);
    try {
      const r = await apiClient.post('/products', {
        name_en: name, name_ar: name, purchase_price: num(qaPrice),
        retail_price: 0, quantity: 0, family_id: qaFam || undefined,
      });
      const created = r.data;
      toast.success(isAr ? 'أُنشئ المكوّن وأُضيف للفاتورة' : 'Créé');
      setQaOpen(false); setQaName(''); setQaPrice('');
      setItems(prev => [...prev, {
        product_id: created.id, product_name: created.name_ar || name,
        quantity: '1', unit_price: String(num(qaPrice) || created.purchase_price || 0),
        retail_price: null, update_product_prices: true,
      }]);
    } catch (e) { toast.error(errText(e)); }
    finally { setQaBusy(false); }
  };

  const save = async () => {
    setErrMsg('');
    if (!supplierId) { setErrMsg(isAr ? 'اختر المورد' : 'Choisissez le fournisseur'); return; }
    if (!items.length) { setErrMsg(isAr ? 'أضف منتجًا واحدًا على الأقل للفاتورة' : 'Ajoutez un produit'); return; }
    for (const it of items) {
      if (!(num(it.quantity) > 0) || num(it.unit_price) < 0) {
        setErrMsg(isAr ? `كمية أو سعر غير صالح في صنف «${it.product_name}»` : 'Quantité/prix invalide');
        return;
      }
    }
    if (num(paid) > total + 0.01) {
      setErrMsg(isAr ? `المبلغ المدفوع (${fmt(num(paid))}) أكبر من إجمالي الفاتورة الجديد (${fmt(total)})` : 'Montant payé > total');
      return;
    }
    setBusy(true);
    try {
      const r = await apiClient.put(`/purchases/${purchaseId}`, {
        items: items.map(it => ({
          product_id: it.product_id, product_name: it.product_name,
          quantity: num(it.quantity), unit_price: num(it.unit_price),
          update_product_prices: it.update_product_prices !== false,
          retail_price: it.retail_price ?? null,
        })),
        supplier_id: supplierId,
        paid_amount: paidN,
        payment_method: method,
        code: code || '',
        notes: notes || '',
      });
      toast.success(isAr ? 'تم حفظ تعديلات الفاتورة وتحديث المخزون والمورد تلقائيًا' : 'Mise à jour réussie');
      if (onSaved) onSaved(r.data?.purchase || null);
      onOpenChange(false);
    } catch (e) {
      const msg = errText(e) || (isAr ? 'فشل حفظ التعديل' : 'Échec');
      setErrMsg(msg); toast.error(msg);
    } finally { setBusy(false); }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => { if (!busy) onOpenChange(o); }}>
      <DialogContent className="max-w-5xl max-h-[92vh] overflow-y-auto" dir={isAr ? 'rtl' : 'ltr'} data-testid="full-edit-purchase-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 flex-wrap">
            <Package className="h-5 w-5 text-primary" />
            {isAr ? 'تعديل كامل للمشتريات' : 'Modification complète de l’achat'}
            {orig && <span className="font-mono text-sm bg-primary/10 text-primary px-2 py-0.5 rounded">{orig.code || orig.invoice_number}</span>}
          </DialogTitle>
        </DialogHeader>

        {loading ? (
          <div className="py-16 flex items-center justify-center gap-2 text-muted-foreground"><Loader2 className="h-5 w-5 animate-spin" />{isAr ? 'جارٍ جلب العملية كاملة…' : 'Chargement…'}</div>
        ) : orig ? (
          <div className="space-y-4">
            {errMsg && <div className="rounded-lg bg-red-50 border border-red-200 text-red-700 p-3 text-sm font-bold" data-testid="full-edit-error">{errMsg}</div>}

            {/* Header fields */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 rounded-xl border p-3 bg-muted/20">
              <div>
                <Label className="text-xs font-bold">{isAr ? 'المورد' : 'Fournisseur'}</Label>
                <select value={supplierId} onChange={e => setSupplierId(e.target.value)} className="mt-1 w-full h-10 rounded-md border bg-background px-2 text-sm" data-testid="full-edit-supplier">
                  {(suppliers || []).map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
                </select>
              </div>
              <div>
                <Label className="text-xs font-bold">{isAr ? 'صندوق الدفع (المصدر)' : 'Caisse / Moyen'}</Label>
                <select value={method} onChange={e => setMethod(e.target.value)} className="mt-1 w-full h-10 rounded-md border bg-background px-2 text-sm" data-testid="full-edit-method">
                  {(method && !boxes.some(b => b.id === method)) && <option value={method}>{method}</option>}
                  {(boxes.length ? boxes : [{ id: 'cash', name: 'الصندوق النقدي' }]).map(b => <option key={b.id} value={b.id}>{b.name || b.name_fr || b.id}</option>)}
                </select>
              </div>
              <div>
                <Label className="text-xs font-bold">{isAr ? 'رمز الفاتورة' : 'Code'}</Label>
                <Input value={code} onChange={e => setCode(e.target.value)} className="mt-1 h-10" data-testid="full-edit-code" />
              </div>
            </div>

            {/* Items table */}
            <div className="rounded-xl border overflow-x-auto" data-testid="full-edit-items">
              <table className="w-full text-xs min-w-[760px]">
                <thead className="bg-muted/60 font-bold">
                  <tr>
                    <th className="p-2 text-right">{isAr ? 'المنتج / المكوّن' : 'Produit'}</th>
                    <th className="p-2 w-28 text-center">{isAr ? 'الكمية' : 'Qté'}</th>
                    <th className="p-2 w-32 text-center">{isAr ? 'سعر الوحدة' : 'Prix unitaire'}</th>
                    <th className="p-2 w-28 text-center">{isAr ? 'إجمالي السطر' : 'Total'}</th>
                    <th className="p-2 w-32 text-center">{isAr ? 'مساعدات' : 'Aide'}</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((it, idx) => {
                    const prod = prodMap.get(it.product_id) || {};
                    const isFinal = Number(prod.retail_price || 0) > 0;
                    const qty = num(it.quantity), up = num(it.unit_price);
                    const suspicious = (qty === 1 && up >= 200) || (Number(prod.purchase_price || 0) > 0 && up > 2.5 * Number(prod.purchase_price));
                    return (
                      <Fragment key={`frag-${it.product_id}-${idx}`}>
                        <tr className="border-t hover:bg-muted/10" data-testid={`full-edit-row-${idx}`}>
                          <td className="p-2">
                            <div className="font-bold text-sm">{it.product_name}</div>
                            <div className="flex items-center gap-1 flex-wrap mt-0.5">
                              {prod.family_name && <span className="text-[10px] text-muted-foreground">{prod.family_name}</span>}
                              {isFinal && <Badge variant="destructive" className="text-[9px] px-1.5 py-0">{isAr ? 'منتج نهائي للبيع — وليس مكوّنًا خامًا' : 'Produit fini'}</Badge>}
                              {suspicious && (
                                <span className="text-[10px] text-amber-700 font-bold flex items-center gap-0.5" data-testid={`full-edit-warn-${idx}`}>
                                  <AlertTriangle className="h-3 w-3" />{isAr ? 'راجع الكمية — قد يكون المبلغ سعر كرتون كامل' : 'Vérifiez qté/prix'}
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="p-2">
                            <div className="flex items-center gap-1 justify-center">
                              <Button size="icon" variant="outline" className="h-7 w-7 shrink-0" onClick={() => patchItem(idx, { quantity: String(Math.max(0.01, +(qty - 1).toFixed(3))) })}><Minus className="h-3 w-3" /></Button>
                              <Input type="number" step="any" min="0" value={it.quantity} onChange={e => patchItem(idx, { quantity: e.target.value })}
                                className="h-8 w-20 text-center font-bold" data-testid={`full-edit-qty-${idx}`} />
                              <Button size="icon" variant="outline" className="h-7 w-7 shrink-0" onClick={() => patchItem(idx, { quantity: String(+(qty + 1).toFixed(3)) })}><Plus className="h-3 w-3" /></Button>
                            </div>
                          </td>
                          <td className="p-2">
                            <Input type="number" step="any" min="0" value={it.unit_price} onChange={e => patchItem(idx, { unit_price: e.target.value })}
                              className="h-8 text-center font-bold" data-testid={`full-edit-price-${idx}`} />
                          </td>
                          <td className="p-2 text-center font-bold text-primary text-sm" data-testid={`full-edit-linetotal-${idx}`}>{fmt(qty * up)}</td>
                          <td className="p-2 text-center">
                            <div className="flex items-center justify-center gap-1">
                              <Button size="sm" variant="outline" className="h-7 px-1.5 text-[10px]" onClick={() => setPackFor(packFor?.idx === idx ? null : { idx, packPrice: String(up), units: '24' })} data-testid={`full-edit-pack-${idx}`}>
                                {isAr ? 'كرتون' : 'Carton'}
                              </Button>
                              <Button size="icon" variant="ghost" className="h-7 w-7 text-red-600" onClick={() => removeItem(idx)} data-testid={`full-edit-remove-${idx}`} title={isAr ? 'حذف الصنف من الفاتورة' : 'Retirer'}>
                                <Trash2 className="h-3.5 w-3.5" />
                              </Button>
                            </div>
                          </td>
                        </tr>
                        {packFor?.idx === idx && (
                          <tr key={`pack-${idx}`} className="bg-amber-50/70 border-t" data-testid="pack-calc-row">
                            <td colSpan={5} className="p-2.5">
                              <div className="flex items-center gap-2 flex-wrap text-xs">
                                <b>{isAr ? 'حاسبة الكرتون/العبوة:' : 'Calcul carton :'}</b>
                                <span>{isAr ? 'عدد الكراتين المشتراة = الكمية الحالية (' + qty + ')' : 'Cartons = ' + qty}</span>
                                <span>{isAr ? 'سعر الكرتون الواحد:' : 'Prix carton:'}</span>
                                <Input type="number" className="h-8 w-28 bg-white" value={packFor.packPrice} onChange={e => setPackFor({ ...packFor, packPrice: e.target.value })} data-testid="pack-price-input" />
                                <span>{isAr ? 'عدد الوحدات داخل الكرتون:' : 'Unités / carton:'}</span>
                                <Input type="number" className="h-8 w-20 bg-white" value={packFor.units} onChange={e => setPackFor({ ...packFor, units: e.target.value })} data-testid="pack-units-input" />
                                <Button size="sm" className="h-8" onClick={() => applyPackCalc(idx)} data-testid="pack-apply-btn">{isAr ? 'تطبيق التفكيك' : 'Appliquer'}</Button>
                                <Button size="sm" variant="ghost" className="h-8" onClick={() => setPackFor(null)}><X className="h-3 w-3" /></Button>
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
              {items.length === 0 && <p className="text-center text-sm text-muted-foreground py-6">{isAr ? 'لا أصناف — أضف منتجات من الأسفل' : 'Aucun produit'}</p>}
            </div>

            {/* Add products search */}
            <div className="rounded-xl border p-3 space-y-2 bg-emerald-50/30" data-testid="full-edit-add-zone">
              <div className="flex items-center justify-between flex-wrap gap-2">
                <Label className="font-bold text-xs flex items-center gap-1"><Plus className="h-3.5 w-3.5" />{isAr ? 'إضافة منتجات أخرى للفاتورة' : 'Ajouter d’autres produits'}</Label>
                <div className="flex items-center gap-2">
                  <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={() => setQaOpen(v => !v)} data-testid="full-edit-qa-toggle">
                    <PackagePlus className="h-3.5 w-3.5 ml-1" />{isAr ? 'منتج مكوّن غير موجود؟ إضافته' : 'Créer ingrédient'}
                  </Button>
                  <label className="flex items-center gap-1 text-[11px] cursor-pointer">
                    <input type="checkbox" checked={showFinal} onChange={e => setShowFinal(e.target.checked)} data-testid="full-edit-show-final" />
                    {isAr ? 'إظهار المنتجات النهائية' : 'Produits finis'}
                  </label>
                </div>
              </div>
              <div className="relative">
                <Search className="h-4 w-4 absolute right-3 top-1/2 -translate-y-1/2 text-muted-foreground" />
                <Input value={q} onChange={e => setQ(e.target.value)} placeholder={isAr ? 'ابحث باسم المنتج أو الباركود لإضافته… (الأصناف الموجودة تزداد كميتها)' : 'Rechercher…'}
                  className="pr-9 bg-white" data-testid="full-edit-search" />
              </div>
              {filteredToAdd.length > 0 && (
                <div className="border rounded-lg bg-white divide-y max-h-48 overflow-y-auto">
                  {filteredToAdd.map(p => (
                    <button key={p.id} type="button" onClick={() => addProductToList(p)} className="w-full flex items-center justify-between px-3 py-2 text-xs hover:bg-emerald-50 text-right"
                      data-testid={`full-edit-add-${p.id}`}>
                      <span className="font-bold">{p.name_ar || p.name} {p.family_name ? <span className="text-muted-foreground font-normal">({p.family_name})</span> : ''}</span>
                      <span className="text-primary font-bold">{isAr ? 'سعر شراء سابق:' : ''} {fmt(p.purchase_price)} دج <span className="bg-emerald-600 text-white rounded px-1.5 py-0.5 ml-1">+</span></span>
                    </button>
                  ))}
                </div>
              )}
              {qaOpen && (
                <div className="rounded-lg border bg-white p-3 space-y-2" data-testid="full-edit-qa-box">
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                    <Input placeholder={isAr ? 'اسم المكوّن الجديد (مفرد — لا تدمج عدة أصناف بـ+)' : 'Nom ingrédient'} value={qaName} onChange={e => setQaName(e.target.value)} data-testid="full-edit-qa-name" />
                    <Input type="number" step="any" placeholder={isAr ? 'سعر الوحدة الواحدة (لا سعر الكرتون!)' : 'Prix unitaire'} value={qaPrice} onChange={e => setQaPrice(e.target.value)} data-testid="full-edit-qa-price" />
                    <select value={qaFam} onChange={e => setQaFam(e.target.value)} className="h-10 rounded-md border bg-background px-2 text-xs" data-testid="full-edit-qa-fam">
                      <option value="">{isAr ? '— اختر العائلة —' : 'Famille'}</option>
                      {fams.map(f => <option key={f.id} value={f.id}>{f.name_ar || f.name_en || f.name}</option>)}
                    </select>
                  </div>
                  {qaMatches.length > 0 && (
                    <div className="rounded-lg bg-amber-50 border border-amber-200 p-2 text-xs space-y-1" data-testid="full-edit-qa-matches">
                      <p className="font-bold text-amber-800">{isAr ? 'موجود منتجات مشابهة بالفعل — اختر منها بدل إنشاء منتج جديد مكرر:' : 'Existe déjà — utilisez plutôt :'}</p>
                      {qaMatches.map(p => (
                        <div key={p.id} className="flex items-center justify-between gap-2 border-t border-amber-200 pt-1">
                          <span className="font-bold">{p.name_ar || p.name} {p.family_name ? `(${p.family_name})` : ''} — سعره {fmt(p.purchase_price)} دج</span>
                          <Button size="sm" variant="outline" className="h-7 text-[11px]" onClick={() => { addProductToList(p); setQaName(''); setQaOpen(false); }} data-testid={`full-edit-use-existing-${p.id}`}>
                            {isAr ? 'استخدم الموجود' : 'Utiliser'}
                          </Button>
                        </div>
                      ))}
                    </div>
                  )}
                  <Button size="sm" onClick={quickCreate} disabled={qaBusy} data-testid="full-edit-qa-submit">{qaBusy ? '…' : (isAr ? 'إنشاء وإدراج في التعديل' : 'Créer')}</Button>
                </div>
              )}
            </div>

            {/* Payment & totals */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="space-y-2">
                <Label className="font-bold text-xs">{isAr ? 'المبلغ المدفوع نقدًا/من الصندوق' : 'Montant payé'}</Label>
                <Input type="number" step="any" min="0" value={paid} onChange={e => setPaid(e.target.value)} className="h-11 text-lg font-black" data-testid="full-edit-paid" />
                <div className="flex gap-2 flex-wrap">
                  <Button size="sm" variant="outline" className="h-8 text-xs" onClick={() => setPaid(String(total.toFixed(2)))} data-testid="full-edit-payfull">{isAr ? 'دفع كامل' : 'Tout payer'}</Button>
                  <Button size="sm" variant="outline" className="h-8 text-xs" onClick={() => setPaid('0')} data-testid="full-edit-payzero">{isAr ? 'دين كامل (0)' : 'À crédit (0)'}</Button>
                  <Button size="sm" variant="outline" className="h-8 text-xs" onClick={() => setPaid(String(oldPaid))}>{isAr ? 'المدفوع القديم' : 'Ancien payé'}</Button>
                </div>
                <Input value={notes} onChange={e => setNotes(e.target.value)} placeholder={isAr ? 'ملاحظات على الفاتورة (اختياري)' : 'Notes'} className="mt-2" data-testid="full-edit-notes" />
              </div>
              <div className="rounded-xl border p-3 bg-muted/30 space-y-1.5 text-sm" data-testid="full-edit-summary">
                <div className="flex justify-between text-xs text-muted-foreground">
                  <span>{isAr ? 'الإجمالي القديم:' : 'Ancien total'}</span><span>{fmt(oldTotal)} دج</span>
                </div>
                <div className="flex justify-between font-black text-base">
                  <span>{isAr ? 'الإجمالي الجديد:' : 'Nouveau total'}</span><span className="text-primary" data-testid="full-edit-total">{fmt(total)} دج</span>
                </div>
                <div className="flex justify-between"><span>{isAr ? 'المدفوع الجديد:' : 'Payé'}</span><span className="font-bold text-emerald-700">{fmt(paidN)} دج</span></div>
                <div className="flex justify-between"><span>{isAr ? 'المتبقي (دين للمورد):' : 'Reste'}</span><span className="font-bold text-red-600">{fmt(remaining)} دج</span></div>
                {(Math.abs(total - oldTotal) > 0.01 || Math.abs(paidN - oldPaid) > 0.01) && (
                  <p className="text-[11px] bg-blue-50 text-blue-800 rounded p-2 mt-1 leading-relaxed" data-testid="full-edit-delta-note">
                    {isAr ? `عند الحفظ: سيتغير رصيد المورد بمقدار ${(remaining - Number(orig.remaining || 0)) >= 0 ? '+' : ''}${fmt(remaining - Number(orig.remaining || 0))} دج، ويتغير المبلغ المخرج من الصندوق بمقدار ${(paidN - oldPaid) >= 0 ? '+' : ''}${fmt(paidN - oldPaid)} دج، ويُعدَّل المخزون وأسعار التكلفة تلقائيًا حسب فروق الكميات.` : ''}
                  </p>
                )}
              </div>
            </div>

            <div className="flex gap-2 justify-end pt-2 border-t">
              <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>{isAr ? 'إلغاء' : 'Annuler'}</Button>
              <Button onClick={save} disabled={busy} className="min-w-[160px] font-bold" data-testid="full-edit-save">
                {busy ? <Loader2 className="h-4 w-4 animate-spin ml-1" /> : <Save className="h-4 w-4 ml-1" />}
                {isAr ? 'حفظ التعديلات الكاملة' : 'Enregistrer'}
              </Button>
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
