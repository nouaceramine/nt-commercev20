import { useState, useEffect, useCallback } from 'react';
import { Layout } from '../components/Layout';
import { useLanguage } from '../contexts/LanguageContext';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';
import { Card, CardContent } from '../components/ui/card';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../components/ui/dialog';
import { Input } from '../components/ui/input';
import { Select as _Select, SelectContent as _SelectContent, SelectItem as _SelectItem, SelectTrigger as _SelectTrigger, SelectValue as _SelectValue } from '../components/ui/select';
import { toast } from 'sonner';
import apiClient from '../lib/apiClient';
import { Truck as _Truck, Package, Plus, Star, DollarSign as _DollarSign, Clock, ShoppingCart } from 'lucide-react';

export default function SupplierTrackingPage() {
  const { language } = useLanguage();
  const isAr = language === 'ar';
  const [tab, setTab] = useState('goods');
  const [goods, setGoods] = useState([]);
  const [orders, setOrders] = useState([]);
  const [stats, setStats] = useState({});
  const [loading, setLoading] = useState(true);
  const [showAddGoods, setShowAddGoods] = useState(false);
  const [showCreateOrder, setShowCreateOrder] = useState(false);
  const [goodsForm, setGoodsForm] = useState({ supplier_id: '', product_id: '', purchase_price: 0, quality_rating: 5, is_preferred: false });
  const [orderForm, setOrderForm] = useState({ supplier_id: '', items: [], notes: '' });
  const [orderItem, setOrderItem] = useState({ product_id: '', product_name: '', quantity: 1, unit_price: 0 });
  const [products, setProducts] = useState([]);
  const [suppliers, setSuppliers] = useState([]);

  const token = localStorage.getItem('token');
  const headers = { Authorization: `Bearer ${token}` };

  const fetchData = useCallback(async () => {
    const headers = { Authorization: `Bearer ${localStorage.getItem('token')}` };
    try {
      const [gRes, oRes, sRes] = await Promise.all([
        apiClient.get(`/supplier-tracking/goods`, { headers }),
        apiClient.get(`/supplier-tracking/orders`, { headers }),
        apiClient.get(`/supplier-tracking/stats`, { headers }),
      ]);
      setGoods(gRes.data);
      setOrders(oRes.data);
      setStats(sRes.data);
    } catch (e) { console.error(e); }
    setLoading(false);
  }, []);

  useEffect(() => { fetchData(); }, [fetchData]);

  // P681: load catalog products & suppliers for pickers (best-effort, non-blocking)
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const r = await apiClient.get('/products?limit=5000');
        if (!cancelled) setProducts(Array.isArray(r.data) ? r.data : (r.data?.items || []));
      } catch (_e) {}
      try {
        const r = await apiClient.get('/suppliers?limit=1000');
        if (!cancelled) setSuppliers(Array.isArray(r.data) ? r.data : (r.data?.items || []));
      } catch (_e) {}
    })();
    return () => { cancelled = true; };
  }, []);

  const addGoods = async () => {
    try {
      await apiClient.post(`/supplier-tracking/goods`, goodsForm, { headers });
      toast.success(isAr ? 'تم الإضافة' : 'Ajouté');
      setShowAddGoods(false);
      fetchData();
    } catch (err) { toast.error(err?.response?.data?.detail || (isAr ? 'تعذّر حفظ الربط' : 'Erreur')); }
  };

  const addOrderItem = () => {
    if (!orderItem.product_name || orderItem.quantity <= 0) return;
    setOrderForm(prev => ({ ...prev, items: [...prev.items, { ...orderItem }] }));
    setOrderItem({ product_id: '', product_name: '', quantity: 1, unit_price: 0 });
  };

  const onPickOrderProduct = (pid) => {
    const p = products.find(x => x.id === pid);
    if (!p) { setOrderItem(prev => ({ ...prev, product_id: '', product_name: '' })); return; }
    setOrderItem(prev => ({
      ...prev,
      product_id: p.id,
      product_name: p.name_ar || p.name || p.name_en || '',
      unit_price: Number(p.purchase_price) || 0,
    }));
  };

  const onPickGoodsProduct = (pid) => {
    const p = products.find(x => x.id === pid);
    setGoodsForm(prev => ({
      ...prev,
      product_id: pid,
      ...(!prev.purchase_price && p ? { purchase_price: Number(p.purchase_price) || 0 } : {}),
    }));
  };

  const selCls = 'bg-card border border-border rounded-md text-foreground text-sm h-10 px-2 w-full';

  const createOrder = async () => {
    if (!orderForm.supplier_id) { toast.error(isAr ? 'اختر المورد أولاً' : 'Choisissez un fournisseur'); return; }
    try {
      await apiClient.post(`/supplier-tracking/orders`, orderForm, { headers });
      toast.success(isAr ? 'تم إنشاء الطلب' : 'Commande créée');
      setShowCreateOrder(false);
      setOrderForm({ supplier_id: '', items: [], notes: '' });
      fetchData();
    } catch (err) { toast.error(err?.response?.data?.detail || (isAr ? 'تعذّر إنشاء الطلب' : 'Erreur')); }
  };

  const statusColor = (s) => ({ pending: 'bg-amber-500/10 text-amber-400', shipped: 'bg-blue-500/10 text-blue-400', delivered: 'bg-emerald-500/10 text-emerald-400', cancelled: 'bg-red-500/10 text-red-400' }[s] || 'bg-gray-500/10 text-muted-foreground');

  return (
    <Layout>
      <div className="p-4 md:p-6 space-y-6" data-testid="supplier-tracking-page">
        <div className="flex flex-col md:flex-row justify-between items-start md:items-center gap-4">
          <h1 className="text-2xl font-bold text-foreground">{isAr ? 'تتبع الموردين' : 'Suivi Fournisseurs'}</h1>
          <div className="flex gap-2">
            <Button variant="outline" onClick={() => setShowAddGoods(true)} className="gap-2 border-input" data-testid="add-goods-btn"><Package className="w-4 h-4" />{isAr ? 'ربط منتج' : 'Lier produit'}</Button>
            <Button onClick={() => setShowCreateOrder(true)} className="gap-2" data-testid="create-order-btn"><ShoppingCart className="w-4 h-4" />{isAr ? 'طلب جديد' : 'Nouvelle commande'}</Button>
          </div>
        </div>

        {/* Stats */}
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          {[
            { label: isAr ? 'منتجات مربوطة' : 'Produits liés', value: stats.total_goods || 0, icon: Package, color: 'text-blue-400' },
            { label: isAr ? 'إجمالي الطلبات' : 'Total commandes', value: stats.total_orders || 0, icon: ShoppingCart, color: 'text-purple-400' },
            { label: isAr ? 'طلبات معلقة' : 'En attente', value: stats.pending_orders || 0, icon: Clock, color: 'text-amber-400' },
            { label: isAr ? 'موردين مفضلين' : 'Préférés', value: stats.preferred_suppliers || 0, icon: Star, color: 'text-yellow-400' },
          ].map((s, i) => (
            <Card key={`item-${i}`} className="bg-card border-border"><CardContent className="p-4 flex items-center gap-3">
              <s.icon className={`w-8 h-8 ${s.color}`} />
              <div><p className="text-xs text-muted-foreground">{s.label}</p><p className="text-xl font-bold text-foreground">{s.value}</p></div>
            </CardContent></Card>
          ))}
        </div>

        {/* Tabs */}
        <div className="flex gap-2 border-b border-border pb-2">
          <Button variant={tab === 'goods' ? 'default' : 'ghost'} size="sm" onClick={() => setTab('goods')} data-testid="tab-goods">{isAr ? 'المنتجات' : 'Produits'}</Button>
          <Button variant={tab === 'orders' ? 'default' : 'ghost'} size="sm" onClick={() => setTab('orders')} data-testid="tab-orders">{isAr ? 'الطلبات' : 'Commandes'}</Button>
        </div>

        {/* Content */}
        {tab === 'goods' && (
          <div className="space-y-3">
            {loading ? <p className="text-muted-foreground text-center py-8">{isAr ? 'جاري التحميل...' : 'Chargement...'}</p> :
             goods.length === 0 ? <p className="text-muted-foreground text-center py-8">{isAr ? 'لا توجد منتجات مربوطة' : 'Aucun produit lié'}</p> :
             goods.map(g => (
              <Card key={g.id} className="bg-card border-border"><CardContent className="p-3 flex justify-between items-center">
                <div className="flex items-center gap-3">
                  <Package className="w-5 h-5 text-blue-400" />
                  <div><p className="text-foreground text-sm">{g.product_id}</p><p className="text-xs text-muted-foreground">{isAr ? 'مورد' : 'Fournisseur'}: {g.supplier_id} | {g.purchase_price?.toLocaleString()} DA</p></div>
                </div>
                <div className="flex items-center gap-2">
                  <div className="flex items-center gap-1 text-yellow-400"><Star className="w-3 h-3 fill-current" /><span className="text-xs">{g.quality_rating}</span></div>
                  {g.is_preferred && <Badge className="bg-yellow-500/10 text-yellow-400 text-xs">{isAr ? 'مفضل' : 'Préféré'}</Badge>}
                </div>
              </CardContent></Card>
            ))}
          </div>
        )}

        {tab === 'orders' && (
          <div className="space-y-3">
            {orders.length === 0 ? <p className="text-muted-foreground text-center py-8">{isAr ? 'لا توجد طلبات' : 'Aucune commande'}</p> :
             orders.map(o => (
              <Card key={o.id} className="bg-card border-border" data-testid={`order-${o.id}`}><CardContent className="p-4 flex justify-between items-center">
                <div>
                  <div className="flex items-center gap-2"><span className="text-foreground font-medium">{o.order_number}</span><Badge className={statusColor(o.status)}>{o.status}</Badge></div>
                  <p className="text-sm text-muted-foreground">{o.items?.length || 0} {isAr ? 'منتج' : 'produits'} | {(o.total_amount || 0).toLocaleString()} DA</p>
                  <p className="text-xs text-muted-foreground">{new Date(o.created_at).toLocaleString()}</p>
                </div>
              </CardContent></Card>
            ))}
          </div>
        )}

        {/* Add Goods Dialog */}
        <Dialog open={showAddGoods} onOpenChange={setShowAddGoods}>
          <DialogContent className="bg-background border-border text-foreground max-w-md">
            <DialogHeader><DialogTitle>{isAr ? 'ربط منتج بمورد' : 'Lier produit'}</DialogTitle></DialogHeader>
            <div className="space-y-4">
              <select data-testid="goods-supplier-select" className={selCls} value={goodsForm.supplier_id} onChange={e => setGoodsForm({...goodsForm, supplier_id: e.target.value})}>
                <option value="">{isAr ? '— اختر المورد —' : '— Fournisseur —'}</option>
                {suppliers.map(s => <option key={s.id} value={s.id}>{s.name || s.id}</option>)}
              </select>
              <select data-testid="goods-product-select" className={selCls} value={goodsForm.product_id} onChange={e => onPickGoodsProduct(e.target.value)}>
                <option value="">{isAr ? '— اختر المنتج —' : '— Produit —'}</option>
                {products.map(p => <option key={p.id} value={p.id}>{p.name_ar || p.name || p.id}</option>)}
              </select>
              <Input type="number" placeholder={isAr ? 'سعر الشراء' : 'Prix d\'achat'} value={goodsForm.purchase_price} onChange={e => setGoodsForm({...goodsForm, purchase_price: parseFloat(e.target.value) || 0})} className="bg-card border-border" />
              <Button onClick={addGoods} className="w-full">{isAr ? 'حفظ' : 'Enregistrer'}</Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* Create Order Dialog */}
        <Dialog open={showCreateOrder} onOpenChange={setShowCreateOrder}>
          <DialogContent className="bg-background border-border text-foreground max-w-md">
            <DialogHeader><DialogTitle>{isAr ? 'طلب جديد' : 'Nouvelle commande'}</DialogTitle></DialogHeader>
            <div className="space-y-4">
              <select data-testid="order-supplier-select" className={selCls} value={orderForm.supplier_id} onChange={e => setOrderForm({...orderForm, supplier_id: e.target.value})}>
                <option value="">{isAr ? '— اختر المورد —' : '— Fournisseur —'}</option>
                {suppliers.map(s => <option key={s.id} value={s.id}>{s.name || s.id}</option>)}
              </select>
              <div className="border border-border rounded p-3 space-y-2">
                <p className="text-xs text-muted-foreground">{isAr ? 'المنتجات' : 'Produits'} ({orderForm.items.length})</p>
                <select data-testid="order-product-select" className={selCls} value={orderItem.product_id} onChange={e => onPickOrderProduct(e.target.value)}>
                  <option value="">{isAr ? '— اختر منتجًا من الكتالوج —' : '— Produit —'}</option>
                  {products.map(p => <option key={p.id} value={p.id}>{p.name_ar || p.name || p.id}</option>)}
                </select>
                <div className="flex gap-2 items-center">
                  <Input type="number" min="0" placeholder={isAr ? 'سعر' : 'Prix'} data-testid="order-unit-price-input" value={orderItem.unit_price} onChange={e => setOrderItem({...orderItem, unit_price: parseFloat(e.target.value) || 0})} className="bg-card border-border w-20 text-sm" />
                  <Input type="number" min="1" placeholder={isAr ? 'كمية' : 'Qté'} value={orderItem.quantity} onChange={e => setOrderItem({...orderItem, quantity: parseInt(e.target.value) || 1})} className="bg-card border-border w-20 text-sm" />
                  <Button size="sm" data-testid="order-add-item-btn" onClick={addOrderItem}><Plus className="w-3 h-3" /></Button>
                </div>
                {orderForm.items.map((it, i) => <p key={`order-item-${it.product_name}-${i}`} data-testid={`order-line-${i}`} className="text-xs text-muted-foreground">{it.product_name} x{it.quantity} ({it.unit_price})</p>)}
              </div>
              <Button onClick={createOrder} data-testid="order-create-submit" className="w-full">{isAr ? 'إنشاء الطلب' : 'Créer commande'}</Button>
            </div>
          </DialogContent>
        </Dialog>
      </div>
    </Layout>
  );
}
