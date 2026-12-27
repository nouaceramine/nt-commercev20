// واجهة النادل — طاولة → عائلات الأصناف → منتجات العائلة → الإضافات / بدون (نفس منطق POS) → إرسال للمطبخ
import { useState, useEffect, useCallback, useMemo } from 'react';
import apiClient from '../lib/apiClient';
import { errText } from '../lib/errorText';
import { useLanguage } from '../contexts/LanguageContext';
import { Layout } from '../components/Layout';
import { Card, CardContent } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';
import { UtensilsCrossed, Plus, Minus, Send, ArrowRight, Trash2, RefreshCw, Layers, Search } from 'lucide-react';
import { toast } from 'sonner';
import { startRealtime, onEvent, stopRealtime } from '../lib/realtime';

const fmt = (n) => new Intl.NumberFormat('fr-DZ', { maximumFractionDigits: 2 }).format(n || 0);
const GRP_AR = { 'Suppléments': 'الإضافات', 'Extras': 'الإضافات', 'Extras supplémentaires': 'الإضافات', 'Taille': 'الحجم' };
const lineSig = (id, mods, removed) =>
  `${id}|${(mods || []).map(m => m.option).join('+')}|${(removed || []).map(r => r.product_id).sort().join('+')}`;

export default function WaiterPage() {
  const { language } = useLanguage();
  const isAr = language === 'ar';
  const [tables, setTables] = useState([]);
  const [products, setProducts] = useState([]);
  const [familiesDocs, setFamiliesDocs] = useState([]);
  const [visibleFams, setVisibleFams] = useState([]);
  const [selTable, setSelTable] = useState(null);
  const [selFamKey, setSelFamKey] = useState(null);
  const [query, setQuery] = useState('');
  const [order, setOrder] = useState([]); // {key,product_id,name,price,qty,mods,removed}
  const [modFor, setModFor] = useState(null);
  const [modSel, setModSel] = useState({});
  const [remSel, setRemSel] = useState([]);
  const [sending, setSending] = useState(false);

  const fetchAll = useCallback(async () => {
    try {
      const [t, p, f, os] = await Promise.all([
        apiClient.get('/restaurant/tables'),
        apiClient.get('/products'),
        apiClient.get('/product-families').catch(() => ({ data: [] })),
        apiClient.get('/restaurant/settings/orders').catch(() => ({ data: null })),
      ]);
      setTables(Array.isArray(t.data) ? t.data : (t.data?.items || []));
      setProducts(Array.isArray(p.data) ? p.data : (p.data?.items || []));
      setFamiliesDocs(Array.isArray(f.data) ? f.data : []);
      const vf = os.data?.visible_family_ids;
      setVisibleFams(Array.isArray(vf) ? vf : []);
    } catch (_e) { /* صامت */ }
  }, []);
  useEffect(() => {
    fetchAll();
    startRealtime();
    const un1 = onEvent('kitchen_order.created', fetchAll);
    const un2 = onEvent('kitchen_order.updated', fetchAll);
    return () => { un1 && un1(); un2 && un2(); stopRealtime(); };
  }, [fetchAll]);

  const famById = useMemo(() => {
    const m = new Map();
    (familiesDocs || []).forEach(f => { if (f.id) m.set(f.id, f); });
    return m;
  }, [familiesDocs]);
  const prodById = useMemo(() => {
    const m = new Map();
    (products || []).forEach(p => { if (p.id) m.set(p.id, p); });
    return m;
  }, [products]);
  const dn = (x) => (!x ? '' : (isAr ? (x.name_ar || x.name || x.name_en) : (x.name_en || x.name || x.name_ar)));

  const dishes = useMemo(() => (products || []).filter(p =>
    (Number(p.retail_price) || 0) > 0 && p.is_blocked !== true && (!visibleFams.length || visibleFams.includes(p.family_id))
  ), [products, visibleFams]);

  const families = useMemo(() => {
    const m = new Map();
    dishes.forEach(p => {
      const fkey = p.family_id || `name:${p.family_name || 'autre'}`;
      const fdoc = famById.get(p.family_id);
      const label = isAr
        ? (fdoc?.name_ar || p.family_name_ar || p.family_name || 'أخرى')
        : (fdoc?.name_en || p.family_name || fdoc?.name_ar || 'Autres');
      if (!m.has(fkey)) {
        m.set(fkey, { key: fkey, id: p.family_id || '', label, items: [], image: '' });
      }
      const entry = m.get(fkey);
      entry.items.push(p);
      if (!entry.image && p.image_url) entry.image = p.image_url;
    });
    return Array.from(m.values()).sort((a, b) => a.label.localeCompare(b.label, isAr ? 'ar' : 'fr'));
  }, [dishes, famById, isAr]);

  const selFam = useMemo(() => families.find(f => f.key === selFamKey) || null, [families, selFamKey]);
  const famItems = useMemo(() => {
    const list = selFam ? selFam.items : [];
    if (!query.trim()) return list;
    const q = query.trim().toLowerCase();
    return list.filter(p => (p.name_ar || '').toLowerCase().includes(q) || (p.name || '').toLowerCase().includes(q) || (p.name_en || '').toLowerCase().includes(q));
  }, [selFam, query]);

  const addDish = (p, mods = [], removed = []) => {
    const delta = mods.reduce((a, m) => a + (Number(m.price_delta) || 0), 0);
    const key = lineSig(p.id, mods, removed);
    setOrder(prev => {
      const ex = prev.find(o => o.key === key);
      if (ex) return prev.map(o => o.key === key ? { ...o, qty: o.qty + 1 } : o);
      return [...prev, {
        key, product_id: p.id, name: dn(p),
        price: (Number(p.retail_price) || 0) + delta, qty: 1, mods, removed,
      }];
    });
  };
  const openItem = (p) => {
    if ((p.modifier_groups || []).length || (p.removable_ingredients || []).length) {
      setModFor(p); setModSel({}); setRemSel([]);
    } else {
      addDish(p);
    }
  };
  const setQty = (key, q) => setOrder(prev => q <= 0 ? prev.filter(o => o.key !== key) : prev.map(o => o.key === key ? { ...o, qty: q } : o));
  const total = order.reduce((s, o) => s + o.price * o.qty, 0);

  const send = async () => {
    if (!selTable || !order.length || sending) return;
    setSending(true);
    try {
      const r = await apiClient.post('/restaurant/kitchen-orders', {
        source: 'waiter',
        table_id: selTable.id,
        items: order.map(o => ({
          product_id: o.product_id, unit_price: o.price, product_name: o.name, quantity: o.qty,
          modifiers: o.mods.length ? o.mods : null,
          removed_ingredients: o.removed.length ? o.removed : null,
          note: [
            o.mods.length ? o.mods.map(m => m.option).join(' + ') : null,
            o.removed.length ? (isAr ? 'بدون: ' : 'Sans: ') + o.removed.map(x => x.name).join(', ') : null,
          ].filter(Boolean).join(' | ') || null,
        })),
      });
      toast.success((isAr ? 'أُرسل للمطبخ ' : 'Envoyé ') + (r.data.code || ''));
      setOrder([]); setSelTable(null); setSelFamKey(null); setQuery('');
      fetchAll();
    } catch (e) { toast.error(errText(e)); }
    finally { setSending(false); }
  };

  // شاشة اختيار الطاولة
  if (!selTable) return (
    <Layout>
      <div className="p-4 space-y-4" dir="rtl" data-testid="waiter-page">
        <div className="flex items-center justify-between">
          <h1 className="text-xl font-bold flex items-center gap-2"><UtensilsCrossed className="h-6 w-6" /> {isAr ? 'واجهة النادل' : 'Serveur'}</h1>
          <Button variant="outline" size="sm" onClick={fetchAll} data-testid="waiter-refresh"><RefreshCw className="h-4 w-4" /></Button>
        </div>
        <div className="grid grid-cols-3 sm:grid-cols-4 gap-3">
          {tables.map(t => (
            <Card key={t.id}
              className={`cursor-pointer transition-all ${t.status === 'occupied' ? 'border-amber-500 bg-amber-50/60' : 'border-emerald-500/50'}`}
              data-testid={`waiter-table-${t.id}`}
              onClick={() => { setSelTable(t); setSelFamKey(null); setQuery(''); }}>
              <CardContent className="p-4 text-center space-y-1">
                <div className="font-bold text-xl">{t.name}</div>
                <Badge variant={t.status === 'occupied' ? 'secondary' : 'default'} className={t.status === 'occupied' ? '' : 'bg-emerald-600'}>
                  {t.status === 'occupied' ? (isAr ? 'مشغولة — إلحاق' : 'Occupée') : (isAr ? 'فارغة' : 'Libre')}
                </Badge>
              </CardContent>
            </Card>
          ))}
        </div>
        {tables.length === 0 && <p className="text-center text-muted-foreground py-10">{isAr ? 'لا طاولات — أضفها من خريطة الطاولات' : 'Aucune table'}</p>}
      </div>
    </Layout>
  );

  // شاشة الطلب: العائلات أولاً ثم منتجات العائلة المختارة
  return (
    <Layout>
      <div className="p-3 space-y-3 pb-28" dir="rtl" data-testid="waiter-order-page">
        <div className="flex items-center justify-between sticky top-0 bg-background z-10 py-1 gap-2 flex-wrap">
          <div className="flex items-center gap-2 flex-wrap">
            <Button variant="ghost" size="sm" data-testid="waiter-back"
              onClick={() => { if (selFamKey) { setSelFamKey(null); setQuery(''); } else { setSelTable(null); } }}>
              <ArrowRight className="h-5 w-5 ml-1" /> {selTable.name}
            </Button>
            {selFam && (
              <Badge variant="outline" className="text-sm px-2.5 py-1 gap-1" data-testid="waiter-current-family">
                <Layers className="h-3.5 w-3.5" />{selFam.label}
              </Badge>
            )}
          </div>
          <Badge variant="secondary" className="text-base px-3" data-testid="waiter-cart-total">{fmt(total)} {isAr ? 'دج' : 'DA'}</Badge>
        </div>

        {!selFam ? (
          <div data-testid="waiter-families" className="space-y-2">
            <p className="text-sm font-bold text-muted-foreground">{isAr ? 'اختر عائلة المنتجات' : 'Choisissez une famille'}</p>
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-3">
              {families.map(f => (
                <Card key={f.key} className="cursor-pointer hover:border-primary transition-all active:scale-95"
                  onClick={() => { setSelFamKey(f.key); setQuery(''); }} data-testid={`waiter-family-${f.id || f.key}`}>
                  <CardContent className="p-3 flex items-center gap-3">
                    {f.image ? (
                      <img src={f.image} alt="" className="h-14 w-14 rounded-xl object-cover shrink-0" loading="lazy" />
                    ) : (
                      <div className="h-14 w-14 rounded-xl bg-primary/10 flex items-center justify-center shrink-0"><Layers className="h-6 w-6 text-primary" /></div>
                    )}
                    <div className="min-w-0">
                      <p className="font-black text-base leading-snug">{f.label}</p>
                      <p className="text-xs text-muted-foreground mt-0.5">{f.items.length} {isAr ? 'صنف' : 'articles'}</p>
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          </div>
        ) : (
          <div data-testid="waiter-items" className="space-y-2">
            <div className="flex items-center gap-2">
              <div className="relative flex-1">
                <Search className="h-4 w-4 absolute right-3 top-1/2 -translate-y-1/2 text-muted-foreground" />
                <input value={query} onChange={e => setQuery(e.target.value)}
                  placeholder={isAr ? 'بحث داخل العائلة…' : 'Rechercher…'}
                  className="w-full border rounded-lg pr-9 pl-3 h-10 text-sm bg-background" data-testid="waiter-search" />
              </div>
              <Button variant="outline" size="sm" onClick={() => { setSelFamKey(null); setQuery(''); }} data-testid="waiter-all-families">
                {isAr ? 'كل العائلات' : 'Familles'}
              </Button>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-2">
              {famItems.map(p => (
                <Button key={p.id} variant="outline" className="h-auto min-h-[88px] flex-col py-2 px-2 gap-1 items-center"
                  data-testid={`waiter-item-${p.id}`}
                  onClick={() => openItem(p)}>
                  {p.image_url && <img src={p.image_url} alt="" className="h-12 w-12 rounded-lg object-cover" loading="lazy" />}
                  <span className="font-bold text-sm leading-tight text-center">{dn(p)}</span>
                  <span className="text-primary font-bold text-sm">{fmt(p.retail_price)} {isAr ? 'دج' : 'DA'}</span>
                  {((p.modifier_groups || []).length || (p.removable_ingredients || []).length) > 0 && (
                    <span className="text-[10px] text-muted-foreground">{isAr ? 'إضافات / بدون' : 'Options'}</span>
                  )}
                </Button>
              ))}
              {famItems.length === 0 && <p className="col-span-full text-center text-muted-foreground py-6">{isAr ? 'لا أصناف مطابقة' : 'Aucun article'}</p>}
            </div>
          </div>
        )}

        {order.length > 0 && (
          <div className="border rounded-lg divide-y bg-card" data-testid="waiter-order-list">
            <div className="px-3 py-2 text-xs font-bold text-muted-foreground bg-muted/40">{isAr ? 'الطلب الحالي للطاولة' : 'Commande en cours'} ({order.reduce((s, o) => s + o.qty, 0)})</div>
            {order.map(o => (
              <div key={o.key} className="flex items-center gap-2 p-2" data-testid={`waiter-line-${o.product_id}`}>
                <div className="flex-1 min-w-0">
                  <p className="font-semibold text-sm">{o.name} — {fmt(o.price * o.qty)}</p>
                  {o.mods.length > 0 && <p className="text-xs text-emerald-700">{o.mods.map(m => m.option).join(' + ')}</p>}
                  {o.removed.length > 0 && <p className="text-xs text-red-600">{isAr ? 'بدون: ' : 'Sans: '}{o.removed.map(x => x.name).join(', ')}</p>}
                </div>
                <Button size="sm" variant="outline" className="h-9 w-9 p-0" onClick={() => setQty(o.key, o.qty - 1)} data-testid={`waiter-minus-${o.product_id}`}>{o.qty === 1 ? <Trash2 className="h-4 w-4" /> : <Minus className="h-4 w-4" />}</Button>
                <span className="w-6 text-center font-bold">{o.qty}</span>
                <Button size="sm" variant="outline" className="h-9 w-9 p-0" onClick={() => setQty(o.key, o.qty + 1)} data-testid={`waiter-plus-${o.product_id}`}><Plus className="h-4 w-4" /></Button>
              </div>
            ))}
          </div>
        )}
        <Button className="fixed bottom-20 md:bottom-4 inset-x-4 z-20 min-h-[52px] text-lg shadow-lg" disabled={!order.length || sending}
          onClick={send} data-testid="waiter-send-btn">
          <Send className="h-5 w-5 ml-2" /> {isAr ? 'إرسال للمطبخ' : 'Envoyer'} ({order.reduce((s, o) => s + o.qty, 0)})
        </Button>

        {modFor && (
          <div className="fixed inset-0 z-30 bg-black/50 flex items-end sm:items-center justify-center" onClick={() => setModFor(null)}>
            <div className="bg-background w-full sm:max-w-lg rounded-t-2xl sm:rounded-2xl p-4 space-y-4 max-h-[85vh] overflow-y-auto" onClick={e => e.stopPropagation()} data-testid="waiter-mod-dialog">
              <div className="flex items-center gap-3">
                {modFor.image_url && <img src={modFor.image_url} alt="" className="h-14 w-14 rounded-xl object-cover" />}
                <div>
                  <h3 className="font-bold text-lg">{dn(modFor)}</h3>
                  <p className="text-primary font-bold text-sm">{fmt(modFor.retail_price)} {isAr ? 'دج' : 'DA'}</p>
                </div>
              </div>
              {(modFor.modifier_groups || []).map(g => (
                <div key={g.name}>
                  <p className="font-semibold text-sm mb-1.5">
                    {(isAr ? (GRP_AR[g.name] || g.name) : g.name)}{g.required ? ' *' : ''}
                    <span className="text-[10px] text-muted-foreground font-normal mr-2">{g.max_select === 1 ? (isAr ? '(اختيار واحد)' : '(choix unique)') : (isAr ? '(اختيارات متعددة)' : '(plusieurs)')}</span>
                  </p>
                  <div className="flex flex-wrap gap-2">
                    {(g.options || []).map(op => {
                      const sel = (modSel[g.name] || []).includes(op.name);
                      const lbl = (op.product_id && prodById.get(op.product_id)) ? dn(prodById.get(op.product_id)) : op.name;
                      return (
                        <Button key={op.name} size="sm" variant={sel ? 'default' : 'outline'} className="min-h-[44px]"
                          data-testid={`waiter-mod-${op.name}`}
                          onClick={() => setModSel(prev => {
                            const cur = prev[g.name] || [];
                            const next = cur.includes(op.name) ? cur.filter(x => x !== op.name)
                              : (g.max_select === 1 ? [op.name] : [...cur, op.name]);
                            return { ...prev, [g.name]: next };
                          })}>
                          {lbl}{op.price_delta ? ` (+${fmt(op.price_delta)})` : ''}
                        </Button>
                      );
                    })}
                  </div>
                </div>
              ))}
              {(modFor.removable_ingredients || []).length > 0 && (
                <div data-testid="waiter-without-group">
                  <p className="font-semibold text-sm mb-1.5 text-red-600">{isAr ? 'بدون (حذف مكوّنات)' : 'Sans (retirer)'}</p>
                  <div className="flex flex-wrap gap-2">
                    {(modFor.removable_ingredients || []).map(ri => {
                      const sel = remSel.includes(ri.product_id);
                      const prod = ri.product_id ? prodById.get(ri.product_id) : null;
                      const lbl = prod ? dn(prod) : (isAr ? (ri.name_ar || ri.name) : (ri.name_en || ri.name));
                      return (
                        <Button key={ri.product_id || ri.name} size="sm" variant={sel ? 'destructive' : 'outline'} className="min-h-[44px]"
                          data-testid={`waiter-without-${ri.product_id}`}
                          onClick={() => setRemSel(prev => prev.includes(ri.product_id) ? prev.filter(x => x !== ri.product_id) : [...prev, ri.product_id])}>
                          {isAr ? 'بدون ' : 'Sans '}{lbl}
                        </Button>
                      );
                    })}
                  </div>
                </div>
              )}
              <Button className="w-full min-h-[48px]" data-testid="waiter-mod-confirm"
                onClick={() => {
                  const groups = modFor?.modifier_groups || [];
                  for (const g of groups) if (g.required && !(modSel[g.name] || []).length) { toast.error((isAr ? 'اختر من: ' : 'Choix: ') + g.name); return; }
                  const mods = [];
                  for (const g of groups) for (const opName of (modSel[g.name] || [])) {
                    const op = (g.options || []).find(o2 => o2.name === opName);
                    if (op) mods.push({ group: g.name, option: op.name, price_delta: Number(op.price_delta) || 0, product_id: op.product_id || null, qty: op.qty || 1 });
                  }
                  const removed = (modFor?.removable_ingredients || [])
                    .filter(ri => remSel.includes(ri.product_id))
                    .map(ri => ({ product_id: ri.product_id, name: ri.name || ri.name_ar || ri.name_en }));
                  addDish(modFor, mods, removed);
                  setModFor(null); setModSel({}); setRemSel([]);
                }}>
                {isAr ? 'إضافة للطلب' : 'Ajouter'}
              </Button>
            </div>
          </div>
        )}
      </div>
    </Layout>
  );
}
