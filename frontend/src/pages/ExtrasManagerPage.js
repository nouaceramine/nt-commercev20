// p621: صفحة «الإضافات والمحذوفات» — لكل منتج: ما يمكن إضافته (إكسترا بسعر)
// وما يمكن حذفه بطلب الزبون («بدون جبن»). المحذوفات لا تُخصم من المخزون عند البيع.
import { useCallback, useEffect, useMemo, useState } from 'react';
import apiClient from '../lib/apiClient';
import { useLanguage } from '../contexts/LanguageContext';
import { Layout } from '../components/Layout';
import { Card, CardContent } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';
import { Input } from '../components/ui/input';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../components/ui/dialog';
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '../components/ui/select';
import { Plus, Trash2, Loader2, UtensilsCrossed, Ban, Sparkles, Save } from 'lucide-react';
import { toast } from 'sonner';

const fmt = (n) => new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 }).format(n ?? 0);

export default function ExtrasManagerPage() {
  const { language } = useLanguage();
  const isAr = language === 'ar';
  const dn = (p) => (isAr ? (p?.name_ar || p?.name) : (p?.name_en || p?.name)) || '';

  const [items, setItems] = useState([]);
  const [ingredients, setIngredients] = useState([]);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState('');

  // edit dialog state
  const [editProd, setEditProd] = useState(null);
  const [groups, setGroups] = useState([]);       // modifier_groups draft
  const [removals, setRemovals] = useState([]);   // removable_ingredients draft
  const [saving, setSaving] = useState(false);

  const fetchAll = useCallback(async () => {
    setLoading(true);
    try {
      const [r1, r2] = await Promise.all([
        apiClient.get('/restaurant/extras-manager'),
        apiClient.get('/products?kind=ingredient&limit=1000').catch(() => ({ data: [] })),
      ]);
      setItems(r1.data?.items || []);
      const ing = Array.isArray(r2.data) ? r2.data : (r2.data?.items || []);
      setIngredients(ing);
    } catch (e) {
      toast.error(isAr ? 'فشل تحميل المنتجات' : 'Échec du chargement');
    } finally { setLoading(false); }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { fetchAll(); }, [fetchAll]);

  const filtered = useMemo(() => {
    const s = q.trim().toLowerCase();
    if (!s) return items;
    return items.filter(p => (dn(p) || '').toLowerCase().includes(s));
  }, [items, q, isAr]); // eslint-disable-line react-hooks/exhaustive-deps

  const openEdit = (p) => {
    setEditProd(p);
    setGroups(JSON.parse(JSON.stringify(p.modifier_groups || [])));
    setRemovals(JSON.parse(JSON.stringify(p.removable_ingredients || [])));
  };

  // ── groups draft helpers ──
  const setOpt = (gi, oi, patch) => setGroups(prev => prev.map((g, i) => i !== gi ? g : {
    ...g, options: g.options.map((o, j) => j !== oi ? o : { ...o, ...patch }),
  }));

  const suggestFromRecipe = () => {
    if (!editProd) return;
    const have = new Set(removals.map(r => r.product_id));
    const add = (editProd.recipe_components || [])
      .filter(c => c.product_id && !have.has(c.product_id))
      .map(c => {
        const ip = ingredients.find(x => x.id === c.product_id);
        return { product_id: c.product_id, name: c.product_name || dn(ip) || '', name_ar: ip?.name_ar || c.product_name || '', name_en: ip?.name_en || '' };
      });
    if (!add.length) { toast.info(isAr ? 'لا مكوّنات جديدة في الوصفة' : 'Rien de nouveau dans la recette'); return; }
    setRemovals(prev => [...prev, ...add]);
  };

  const save = async () => {
    if (!editProd) return;
    setSaving(true);
    try {
      const cleanGroups = groups
        .map(g => ({ ...g, options: (g.options || []).filter(o => (o.name || '').trim()) }))
        .filter(g => (g.name || '').trim());
      await apiClient.put(`/restaurant/extras-manager/${editProd.id}`, {
        modifier_groups: cleanGroups,
        removable_ingredients: removals,
      });
      toast.success(isAr ? 'حُفظت الإضافات والمحذوفات' : 'Enregistré');
      setEditProd(null);
      fetchAll();
    } catch (e) {
      toast.error(e?.response?.data?.detail || (isAr ? 'فشل الحفظ' : 'Échec'));
    } finally { setSaving(false); }
  };

  return (
    <Layout>
      <div className="space-y-4 animate-fade-in" data-testid="extras-manager-page">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h1 className="text-2xl font-bold flex items-center gap-2">
              <UtensilsCrossed className="h-6 w-6 text-primary" />
              {isAr ? 'الإضافات والمحذوفات' : 'Suppléments & Retraits'}
            </h1>
            <p className="text-muted-foreground text-sm mt-1">
              {isAr
                ? 'حدّد لكل منتج الإضافات المسموحة (بسعر) والمكوّنات التي يمكن للزبون حذفها «بدون…»'
                : 'Définissez par produit les suppléments payants et les ingrédients retirables «sans…»'}
            </p>
          </div>
          <Input className="w-full sm:w-72" data-testid="extras-search"
            placeholder={isAr ? 'ابحث عن منتج…' : 'Rechercher…'}
            value={q} onChange={e => setQ(e.target.value)} />
        </div>

        {loading ? (
          <div className="p-10 flex justify-center"><Loader2 className="h-6 w-6 animate-spin" /></div>
        ) : filtered.length === 0 ? (
          <p className="p-10 text-center text-muted-foreground">{isAr ? 'لا منتجات' : 'Aucun produit'}</p>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3" data-testid="extras-grid">
            {filtered.map(p => {
              const gcount = (p.modifier_groups || []).reduce((a, g) => a + (g.options || []).length, 0);
              const rcount = (p.removable_ingredients || []).length;
              return (
                <Card key={p.id} className="overflow-hidden" data-testid={`extras-card-${p.id}`}>
                  <CardContent className="p-3 flex items-center gap-3">
                    {p.image_url ? (
                      <img src={p.image_url} alt="" className="w-14 h-14 rounded-lg object-cover shrink-0" />
                    ) : (
                      <div className="w-14 h-14 rounded-lg bg-muted flex items-center justify-center shrink-0">
                        <UtensilsCrossed className="h-5 w-5 text-muted-foreground" />
                      </div>
                    )}
                    <div className="flex-1 min-w-0">
                      <p className="font-semibold truncate">{dn(p)}</p>
                      <p className="text-xs text-muted-foreground">{fmt(p.retail_price)} دج</p>
                      <div className="flex gap-1.5 mt-1 flex-wrap">
                        <Badge variant="secondary" className="text-[11px]">
                          {isAr ? `إضافات: ${gcount}` : `Suppl.: ${gcount}`}
                        </Badge>
                        <Badge variant={rcount ? 'destructive' : 'outline'} className="text-[11px]">
                          {isAr ? `بدون: ${rcount}` : `Sans: ${rcount}`}
                        </Badge>
                      </div>
                    </div>
                    <Button size="sm" variant="outline" data-testid={`extras-edit-${p.id}`} onClick={() => openEdit(p)}>
                      {isAr ? 'إدارة' : 'Gérer'}
                    </Button>
                  </CardContent>
                </Card>
              );
            })}
          </div>
        )}

        <Dialog open={!!editProd} onOpenChange={(o) => !o && setEditProd(null)}>
          <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto" dir="rtl" data-testid="extras-dialog">
            <DialogHeader>
              <DialogTitle>{isAr ? 'إضافات ومحذوفات: ' : 'Suppléments & retraits: '}{editProd ? dn(editProd) : ''}</DialogTitle>
            </DialogHeader>

            {/* ── الإضافات (modifier groups) ── */}
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="font-bold text-sm">{isAr ? 'الإضافات المسموحة (تُضاف بسعر)' : 'Suppléments autorisés (payants)'}</h3>
                <Button size="sm" variant="outline" data-testid="extras-add-group"
                  onClick={() => setGroups(prev => [...prev, { name: isAr ? 'إضافات' : 'Suppléments', required: false, max_select: 0, options: [] }])}>
                  <Plus className="h-3.5 w-3.5 ml-1" />{isAr ? 'مجموعة' : 'Groupe'}
                </Button>
              </div>
              {groups.map((g, gi) => (
                <div key={gi} className="border rounded-lg p-2.5 space-y-2">
                  <div className="flex items-center gap-2">
                    <Input value={g.name} className="h-8 w-44" data-testid={`extras-group-name-${gi}`}
                      onChange={e => setGroups(prev => prev.map((x, i) => i === gi ? { ...x, name: e.target.value } : x))} />
                    <label className="text-xs flex items-center gap-1">
                      <input type="checkbox" checked={!!g.required}
                        onChange={e => setGroups(prev => prev.map((x, i) => i === gi ? { ...x, required: e.target.checked } : x))} />
                      {isAr ? 'إجباري' : 'Oblig.'}
                    </label>
                    <Button size="icon" variant="ghost" className="h-7 w-7 text-red-500 mr-auto"
                      onClick={() => setGroups(prev => prev.filter((_, i) => i !== gi))}>
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </div>
                  {(g.options || []).map((o, oi) => (
                    <div key={oi} className="flex items-center gap-1.5 flex-wrap">
                      <Input value={o.name} className="h-8 flex-1 min-w-[120px]" data-testid={`extras-opt-name-${gi}-${oi}`}
                        placeholder={isAr ? 'اسم الإضافة' : 'Nom'}
                        onChange={e => setOpt(gi, oi, { name: e.target.value })} />
                      <Input value={o.price_delta ?? ''} className="h-8 w-24" dir="ltr" inputMode="decimal"
                        placeholder={isAr ? 'السعر' : 'Prix'} data-testid={`extras-opt-price-${gi}-${oi}`}
                        onChange={e => setOpt(gi, oi, { price_delta: Number(e.target.value.replace(/[^0-9.-]/g, '')) || 0 })} />
                      <Select value={o.product_id || 'none'}
                        onValueChange={v => setOpt(gi, oi, v === 'none' ? { product_id: null, qty: undefined } : { product_id: v, qty: o.qty || 0.05 })}>
                        <SelectTrigger className="h-8 w-40" data-testid={`extras-opt-ing-${gi}-${oi}`}>
                          <SelectValue placeholder={isAr ? 'مكوّن (مخزون)' : 'Ingrédient'} />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="none">{isAr ? 'بدون خصم مخزون' : 'Sans stock'}</SelectItem>
                          {ingredients.map(ip => (
                            <SelectItem key={ip.id} value={ip.id}>{dn(ip)}</SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      {o.product_id && (
                        <Input value={o.qty ?? ''} className="h-8 w-20" dir="ltr" inputMode="decimal" title={isAr ? 'الكمية المخصومة' : 'Qté'}
                          onChange={e => setOpt(gi, oi, { qty: Number(e.target.value.replace(/[^0-9.]/g, '')) || 0 })} />
                      )}
                      <Button size="icon" variant="ghost" className="h-7 w-7 text-red-500"
                        onClick={() => setGroups(prev => prev.map((x, i) => i !== gi ? x : { ...x, options: x.options.filter((_, j) => j !== oi) }))}>
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  ))}
                  <Button size="sm" variant="ghost" className="text-primary" data-testid={`extras-add-opt-${gi}`}
                    onClick={() => setGroups(prev => prev.map((x, i) => i === gi ? { ...x, options: [...(x.options || []), { name: '', price_delta: 0 }] } : x))}>
                    <Plus className="h-3.5 w-3.5 ml-1" />{isAr ? 'إضافة خيار' : 'Ajouter'}
                  </Button>
                </div>
              ))}
            </div>

            {/* ── المحذوفات «بدون» ── */}
            <div className="space-y-2 border-t pt-3">
              <div className="flex items-center justify-between">
                <h3 className="font-bold text-sm flex items-center gap-1.5">
                  <Ban className="h-4 w-4 text-red-500" />
                  {isAr ? 'مكوّنات يمكن للزبون حذفها «بدون…»' : 'Ingrédients retirables «sans…»'}
                </h3>
                {(editProd?.recipe_components || []).length > 0 && (
                  <Button size="sm" variant="outline" data-testid="extras-suggest-recipe" onClick={suggestFromRecipe}>
                    <Sparkles className="h-3.5 w-3.5 ml-1" />{isAr ? 'اقتراح من الوصفة' : 'Depuis la recette'}
                  </Button>
                )}
              </div>
              <div className="flex flex-wrap gap-2" data-testid="extras-removals-list">
                {removals.map((r, i) => (
                  <Badge key={r.product_id || i} variant="destructive" className="gap-1 py-1.5 px-2.5 text-xs">
                    {isAr ? 'بدون ' : 'Sans '}{r.name_ar || r.name || dn(ingredients.find(x => x.id === r.product_id))}
                    <button type="button" className="mr-1 font-bold" data-testid={`extras-removal-x-${r.product_id}`}
                      onClick={() => setRemovals(prev => prev.filter((_, j) => j !== i))}>×</button>
                  </Badge>
                ))}
                {removals.length === 0 && (
                  <p className="text-xs text-muted-foreground">{isAr ? 'لا محذوفات — الزبون لا يمكنه طلب «بدون» لهذا المنتج' : 'Aucun retrait possible'}</p>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Select value="" onValueChange={v => {
                  if (!v) return;
                  if (removals.some(r => r.product_id === v)) return;
                  const ip = ingredients.find(x => x.id === v);
                  setRemovals(prev => [...prev, { product_id: v, name: ip?.name_ar || ip?.name || '', name_ar: ip?.name_ar || '', name_en: ip?.name_en || ip?.name || '' }]);
                }}>
                  <SelectTrigger className="w-64" data-testid="extras-add-removal">
                    <SelectValue placeholder={isAr ? '+ أضف مكوّنًا قابلًا للحذف…' : '+ Ajouter un ingrédient…'} />
                  </SelectTrigger>
                  <SelectContent>
                    {ingredients.filter(ip => !removals.some(r => r.product_id === ip.id)).map(ip => (
                      <SelectItem key={ip.id} value={ip.id}>{dn(ip)}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <p className="text-[11px] text-muted-foreground">
                {isAr
                  ? 'عند اختيار «بدون» في نقطة البيع: يظهر للطاهي بالأحمر، ولا يُخصم المكوّن من المخزون، والسعر يبقى كما هو.'
                  : '«Sans» au POS: affiché en rouge en cuisine, l\'ingrédient n\'est pas déstocké, prix inchangé.'}
              </p>
            </div>

            <Button className="w-full gap-2" onClick={save} disabled={saving} data-testid="extras-save">
              {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              {isAr ? 'حفظ' : 'Enregistrer'}
            </Button>
          </DialogContent>
        </Dialog>
      </div>
    </Layout>
  );
}
