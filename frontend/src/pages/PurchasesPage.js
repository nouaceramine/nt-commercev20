import { errText } from '../lib/errorText';
import { useState, useEffect, useRef } from 'react';
import apiClient from '../lib/apiClient';
import { useLanguage } from '../contexts/LanguageContext';
import { useAuth } from '../contexts/AuthContext';
import { Layout } from '../components/Layout';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from '../components/ui/tabs';
import { toast } from 'sonner';
import { 
  Plus, 
  Receipt,
  AlertCircle,
  ScanLine,
  Loader2,
  CalendarClock,
} from 'lucide-react';
import { ExportPrintButtons } from '../components/ExportPrintButtons';
import PurchaseDialogs from './purchases/PurchaseDialogs';
import LandedCostsDialog from './purchases/LandedCostsDialog';  // D3
import { PurchaseStats } from './purchases/PurchaseStats';
import { PurchaseHistoryTab } from './purchases/PurchaseHistoryTab';
import { SupplierDebtsTab } from './purchases/SupplierDebtsTab';
import FullEditPurchaseDialog from './purchases/FullEditPurchaseDialog';

export default function PurchasesPage() {
  const { t, language, isRTL } = useLanguage();
  const searchInputRef = useRef(null);
  const remoteSearchSeqRef = useRef(0);  // p174: search race guard
  const [remoteProducts, setRemoteProducts] = useState(null);  // p174: server results (whole catalog)
  
  const [products, setProducts] = useState([]);
  const [suppliers, setSuppliers] = useState([]);
  const [warehouses, setWarehouses] = useState([]);
  const [selectedWarehouse, setSelectedWarehouse] = useState('');
  const [purchases, setPurchases] = useState([]);
  const [supplierDebts, setSupplierDebts] = useState([]);
  const [cart, setCart] = useState([]);
  const [scanningInvoice, setScanningInvoice] = useState(false);  // p150
  const invoiceScanRef = useRef(null);                             // p150
  const [searchQuery, setSearchQuery] = useState('');
  const [showFinalProducts, setShowFinalProducts] = useState(false);  // p556: purchases pick ingredients by default
  const [selectedSupplier, setSelectedSupplier] = useState(null);
  const [paidAmount, setPaidAmount] = useState(0);
  const [paymentMethod, setPaymentMethod] = useState('cash');
  const [paymentType, setPaymentType] = useState('cash'); // cash, credit, partial
  const [notes, setNotes] = useState('');
  const [purchaseCode, setPurchaseCode] = useState('');  // كود الشراء
  const [loading, setLoading] = useState(false);
  const [showNewPurchaseDialog, setShowNewPurchaseDialog] = useState(false);
  const [showPayDebtDialog, setShowPayDebtDialog] = useState(false);
  const [selectedDebt, setSelectedDebt] = useState(null);
  const [debtPaymentAmount, setDebtPaymentAmount] = useState(0);
  const [activeTab, setActiveTab] = useState('purchases');
  
  // Edit/Delete purchase states
  const [showEditPurchaseDialog, setShowEditPurchaseDialog] = useState(false);
  const [editingPurchase, setEditingPurchase] = useState(null);
  const [editPaidAmount, setEditPaidAmount] = useState(0);
  const [editNotes, setEditNotes] = useState('');
  // p672: تعديل كامل + طلبات إلغاء + منع تكرار المنتجات
  const { user: currentUser } = useAuth();
  const isManager = ['admin', 'tenant_admin', 'super_admin', 'manager', 'owner'].includes(currentUser?.role);
  const [fullEditOpen, setFullEditOpen] = useState(false);
  const [fullEditId, setFullEditId] = useState('');
  const [pendingOnly, setPendingOnly] = useState(false);
  const [productFamilies, setProductFamilies] = useState([]);
  const [quickFamId, setQuickFamId] = useState('');

  useEffect(() => {
    apiClient.get('/product-families').then(r => {
      const arr = Array.isArray(r.data) ? r.data : [];
      setProductFamilies(arr);
      const ep = arr.find(f => (f.name_en || f.name || '') === 'Épicerie');
      if (ep) setQuickFamId(prev => prev || ep.id);
    }).catch(() => {});
  }, []);

  const _normName = (s) => String(s || '').toLowerCase().replace(/[أإآ]/g, 'ا').replace(/ة/g, 'ه').replace(/ى/g, 'ي').replace(/\s+/g, ' ').trim();
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [purchaseToDelete, setPurchaseToDelete] = useState(null);
  const [deletingPurchase, setDeletingPurchase] = useState(false);
  const [showViewPurchaseDialog, setShowViewPurchaseDialog] = useState(false);
  const [landedPurchase, setLandedPurchase] = useState(null);  // D3
  const [viewingPurchase, setViewingPurchase] = useState(null);
  
  // New supplier dialog
  const [showNewSupplierDialog, setShowNewSupplierDialog] = useState(false);
  // p620a: إضافة منتج جديد سريعًا من داخل عملية الشراء
  const [showQuickProductDialog, setShowQuickProductDialog] = useState(false);
  const [quickProductData, setQuickProductData] = useState({ name: '', purchase_price: '' });
  const quickMatches = (() => {
    const q = _normName(quickProductData.name);
    if (q.length < 2) return [];
    return (products || []).filter(p => {
      const a = _normName(p.name_ar), b = _normName(p.name);
      return a.includes(q) || b.includes(q) || q.includes(a) && a.length >= 2 || q.includes(b) && b.length >= 2;
    }).slice(0, 6);
  })();
  const quickExactMatch = (quickProductData.name || '').trim().length >= 2
    ? (products || []).find(p => _normName(p.name_ar) === _normName(quickProductData.name) || _normName(p.name) === _normName(quickProductData.name))
    : null;
  const [addingQuickProduct, setAddingQuickProduct] = useState(false);
  // p620b: تسجيل دفعة على فاتورة (المدير يسدد للمورد من المكتب)
  const [showPayPurchaseDialog, setShowPayPurchaseDialog] = useState(false);
  const [payTargetPurchase, setPayTargetPurchase] = useState(null);
  const [payPurchaseAmount, setPayPurchaseAmount] = useState(0);
  const [payPurchaseMethod, setPayPurchaseMethod] = useState('cash');
  const [payingPurchase, setPayingPurchase] = useState(false);
  const [newSupplierData, setNewSupplierData] = useState({
    name: '',
    phone: '',
    email: '',
    address: ''
  });
  const [addingSupplier, setAddingSupplier] = useState(false);
  
  // Edit product prices dialog
  const [showEditPricesDialog, setShowEditPricesDialog] = useState(false);
  const [editingProduct, setEditingProduct] = useState(null);
  const [editPricesData, setEditPricesData] = useState({
    newPurchasePrice: 0,
    wholesalePrice: 0,
    retailPrice: 0,
    margin: 30,
    updateProductPrices: true,
    image: null,
    imagePreview: null
  });
  const [uploadingImage, setUploadingImage] = useState(false);
  const imageInputRef = useRef(null);

  useEffect(() => {
    fetchData();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // p630: مشتريات اليوم الحالي — فلتر سريع يتحدث تلقائيًا كل 24 ساعة (عند منتصف الليل)
  const _dayKey = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const [todayOnly, setTodayOnly] = useState(false);
  const [todayStr, setTodayStr] = useState(() => _dayKey(new Date()));
  useEffect(() => {
    const iv = setInterval(() => {
      const k = _dayKey(new Date());
      if (k !== todayStr) { setTodayStr(k); fetchData(); }  // تجاوز اليوم = تحديث تلقائي
    }, 60000);
    return () => clearInterval(iv);
  }, [todayStr]); // eslint-disable-line react-hooks/exhaustive-deps
  const isPurchaseToday = (p) => {
    try { return _dayKey(new Date(p.created_at)) === todayStr; } catch (_e) { return false; }
  };
  const todayCount = (Array.isArray(purchases) ? purchases : []).filter(isPurchaseToday).length;
  const _baseDisplayPurchases = todayOnly
    ? (Array.isArray(purchases) ? purchases : []).filter(isPurchaseToday)
    : purchases;
  const pendingCancelCount = (Array.isArray(purchases) ? purchases : []).filter(p => p.cancel_request?.status === 'pending').length;
  const displayPurchases = pendingOnly
    ? _baseDisplayPurchases.filter(p => p.cancel_request?.status === 'pending')
    : _baseDisplayPurchases;

  const fetchData = async () => {
    try {
      const [productsRes, suppliersRes, purchasesRes, warehousesRes] = await Promise.all([
        apiClient.get(`/products`).catch(() => ({ data: [] })),
        apiClient.get(`/suppliers`).catch(() => ({ data: [] })),
        apiClient.get(`/purchases`),
        apiClient.get(`/warehouses`).catch(() => ({ data: [] }))
      ]);
      setProducts(productsRes.data);
      setSuppliers(suppliersRes.data);
      setPurchases(purchasesRes.data);
      setWarehouses(Array.isArray(warehousesRes.data) ? warehousesRes.data : []);
      
      // Calculate supplier debts
      calculateSupplierDebts(purchasesRes.data, suppliersRes.data);
    } catch (error) {
      console.error('Error fetching data:', error);
    }
  };

  const calculateSupplierDebts = (purchasesData, suppliersData) => {
    // Safety: ensure arrays
    purchasesData = Array.isArray(purchasesData) ? purchasesData : [];
    suppliersData = Array.isArray(suppliersData) ? suppliersData : [];
    const debts = {};
    purchasesData.forEach(p => {
      if (p.remaining > 0) {
        if (!debts[p.supplier_id]) {
          const supplier = suppliersData.find(s => s.id === p.supplier_id);
          debts[p.supplier_id] = {
            supplier_id: p.supplier_id,
            supplier_name: supplier?.name || p.supplier_name,
            total_debt: 0,
            purchases: []
          };
        }
        debts[p.supplier_id].total_debt += p.remaining;
        debts[p.supplier_id].purchases.push(p);
      }
    });
    setSupplierDebts(Object.values(debts));
  };

// p174: server-side product search — local list is capped, quick-search covers the whole catalog
  useEffect(() => {
    if (!searchQuery) { setRemoteProducts(null); return; }
    const seq = ++remoteSearchSeqRef.current;
    const timer = setTimeout(async () => {
      try {
        const res = await apiClient.get(`/products/quick-search?q=${encodeURIComponent(searchQuery)}&limit=50000`);  // p175: ALL matches
        if (seq === remoteSearchSeqRef.current) setRemoteProducts(res.data?.results || []);
      } catch { /* keep local fallback */ }
    }, 250);
    return () => clearTimeout(timer);
  }, [searchQuery]);

  const _allFiltered = (searchQuery && Array.isArray(remoteProducts)) ? remoteProducts : (Array.isArray(products) ? products.filter(p => {
    const query = searchQuery.toLowerCase();
    return (
      p.name_ar?.toLowerCase().includes(query) ||
      p.name_en?.toLowerCase().includes(query) ||
      p.barcode?.toLowerCase().includes(query) ||
      p.article_code?.toLowerCase().includes(query)
    );
  }) : []);
  // p556: في عملية شراء جديد تظهر المكونات فقط افتراضياً (المنتجات النهائية retail_price>0 مخفية)
  const filteredProducts = showFinalProducts ? _allFiltered : _allFiltered.filter(p => !(Number(p.retail_price) > 0));

  const addToCart = (product) => {
    const safeCart = Array.isArray(cart) ? cart : [];
    const existingItem = safeCart.find(item => item.product_id === product.id);
    if (existingItem) {
      setCart(cart.map(item =>
        item.product_id === product.id
          ? { ...item, quantity: item.quantity + 1, total: (item.quantity + 1) * item.unit_price }
          : item
      ));
    } else {
      setCart([...cart, {
        product_id: product.id,
        product_name: language === 'ar' ? product.name_ar : product.name_en,
        quantity: 1,
        unit_price: product.purchase_price || product.price || 0,
        total: product.purchase_price || product.price || 0,
        // Store original prices for comparison
        originalPurchasePrice: product.purchase_price || 0,
        wholesalePrice: product.wholesale_price || 0,
        retailPrice: product.retail_price || 0,
        newWholesalePrice: product.wholesale_price || 0,
        newRetailPrice: product.retail_price || 0,
        expiryDate: '',
        updatePrices: false,
        productImage: product.image || null
      }]);
    }
  };

  // Open edit prices dialog
  const openEditPricesDialog = (item) => {
    const product = products.find(p => p.id === item.product_id);
    setEditingProduct({ ...item, fullProduct: product });
    setEditPricesData({
      newPurchasePrice: item.unit_price,
      wholesalePrice: item.newWholesalePrice || item.wholesalePrice || 0,
      retailPrice: item.newRetailPrice || item.retailPrice || 0,
      margin: 30,
      updateProductPrices: item.updatePrices || false,
      image: null,
      imagePreview: product?.image || item.productImage || null
    });
    setShowEditPricesDialog(true);
  };

  // Calculate prices based on margin
  const calculatePricesFromMargin = (purchasePrice, margin) => {
    const retailPrice = purchasePrice * (1 + margin / 100);
    const wholesalePrice = purchasePrice * (1 + (margin * 0.7) / 100); // Wholesale margin is 70% of retail margin
    return { wholesalePrice, retailPrice };
  };

  // Handle purchase price change with auto-calculation
  const handlePurchasePriceChange = (newPrice) => {
    const prices = calculatePricesFromMargin(newPrice, editPricesData.margin);
    setEditPricesData(prev => ({
      ...prev,
      newPurchasePrice: newPrice,
      wholesalePrice: Math.round(prices.wholesalePrice * 100) / 100,
      retailPrice: Math.round(prices.retailPrice * 100) / 100
    }));
  };

  // Handle margin change with auto-calculation
  const handleMarginChange = (newMargin) => {
    const prices = calculatePricesFromMargin(editPricesData.newPurchasePrice, newMargin);
    setEditPricesData(prev => ({
      ...prev,
      margin: newMargin,
      wholesalePrice: Math.round(prices.wholesalePrice * 100) / 100,
      retailPrice: Math.round(prices.retailPrice * 100) / 100
    }));
  };

  // Handle image upload
  const handleImageUpload = async (e) => {
    const file = e.target.files[0];
    if (!file) return;

    // Preview
    const reader = new FileReader();
    reader.onload = (event) => {
      setEditPricesData(prev => ({
        ...prev,
        imagePreview: event.target.result,
        image: file
      }));
    };
    reader.readAsDataURL(file);
  };

  // Save edited prices
  const saveEditedPrices = async () => {
    if (!editingProduct) return;

    // Update cart item
    setCart(cart.map(item => {
      if (item.product_id === editingProduct.product_id) {
        return {
          ...item,
          unit_price: editPricesData.newPurchasePrice,
          total: item.quantity * editPricesData.newPurchasePrice,
          newWholesalePrice: editPricesData.wholesalePrice,
          newRetailPrice: editPricesData.retailPrice,
          updatePrices: editPricesData.updateProductPrices,
          productImage: editPricesData.imagePreview
        };
      }
      return item;
    }));

    // If updateProductPrices is true, update the product in database
    if (editPricesData.updateProductPrices) {
      try {
        const token = localStorage.getItem('token');
        const updateData = {
          purchase_price: editPricesData.newPurchasePrice,
          wholesale_price: editPricesData.wholesalePrice,
          retail_price: editPricesData.retailPrice
        };

        // Upload image if changed
        if (editPricesData.image) {
          setUploadingImage(true);
          const formData = new FormData();
          formData.append('file', editPricesData.image);
          
          const uploadRes = await apiClient.post(`/upload/image`, formData, {
            headers: { 
              Authorization: `Bearer ${token}`,
              'Content-Type': 'multipart/form-data'
            }
          });
          updateData.image_url = uploadRes.data.url; // Fixed: use image_url not image
        }

        await apiClient.put(`/products/${editingProduct.product_id}`, updateData);

        toast.success(language === 'ar' ? 'تم تحديث أسعار المنتج' : 'Prix du produit mis à jour');
        fetchData(); // Refresh products
      } catch (error) {
        console.error('Error updating product:', error);
        toast.error(language === 'ar' ? 'خطأ في تحديث المنتج' : 'Erreur de mise à jour');
      } finally {
        setUploadingImage(false);
      }
    }

    setShowEditPricesDialog(false);
    setEditingProduct(null);
  };

  const updateQuantity = (productId, delta) => {
    setCart(cart.map(item => {
      if (item.product_id === productId) {
        const newQty = Math.max(1, item.quantity + delta);
        return { ...item, quantity: newQty, total: newQty * item.unit_price };
      }
      return item;
    }));
  };

  // p579: إدخال الكمية مباشرة من لوحة المفاتيح (بدل الضغط على + مئات المرات)
  const setQuantity = (productId, qty) => {
    const q = Math.max(0.01, Number(qty) || 1);
    setCart(cart.map(item =>
      item.product_id === productId ? { ...item, quantity: q, total: q * item.unit_price } : item
    ));
  };

  const updatePrice = (productId, newPrice) => {
    setCart(cart.map(item => {
      if (item.product_id === productId) {
        return { ...item, unit_price: newPrice, total: item.quantity * newPrice };
      }
      return item;
    }));
  };

  // p168: generic cart patch — direct retail price / expiry date columns
  const patchCartItem = (productId, patch) => {
    setCart(cart.map(item => item.product_id === productId ? { ...item, ...patch } : item));
  };

  const removeFromCart = (productId) => {
    setCart(cart.filter(item => item.product_id !== productId));
  };

  const subtotal = cart.reduce((sum, item) => sum + item.total, 0);
  
  // Auto-set paid amount based on payment type
  useEffect(() => {
    if (paymentType === 'cash') {
      setPaidAmount(subtotal);
    } else if (paymentType === 'credit') {
      setPaidAmount(0);
    }
  }, [paymentType, subtotal]); // eslint-disable-line react-hooks/exhaustive-deps

  // p150: مسح فاتورة شراء بكاميرا الهاتف → Gemini vision → تعبئة المسودة للمراجعة
  const handleInvoiceScan = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) {
      toast.error(language === 'ar' ? 'الصورة أكبر من 8MB' : 'Image supérieure à 8MB');
      return;
    }
    setScanningInvoice(true);
    try {
      const b64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
      const res = await apiClient.post('/purchases/scan-invoice', { image_base64: b64 }, { timeout: 120000 });
      const draft = res.data?.draft;
      if (!res.data?.success || !draft) {
        toast.error(language === 'ar' ? 'تعذرت قراءة الفاتورة' : 'Lecture impossible');
        return;
      }
      const matched = (draft.items || []).filter(it => it.product_id);
      const unmatched = (draft.items || []).filter(it => !it.product_id);
      if (matched.length === 0 && (draft.items || []).length > 0) {
        toast.warning(language === 'ar'
          ? `قُرئت ${draft.items.length} أصناف لكن لا يطابق أيٌّ منها منتجاتك — أضفها يدوياً`
          : `${draft.items.length} articles lus, aucun ne correspond à vos produits`);
      }
      setCart(matched.map(it => ({
        product_id: it.product_id,
        product_name: it.product_name,
        quantity: it.quantity,
        unit_price: it.unit_price,
        total: it.quantity * it.unit_price,
        originalPurchasePrice: it.unit_price,
        updatePrices: false,
        newRetailPrice: 0,
      })));
      if (res.data.matched_supplier_id) setSelectedSupplier(res.data.matched_supplier_id);
      const noteBits = [
        draft.invoice_number ? `فاتورة: ${draft.invoice_number}` : '',
        draft.invoice_date ? `بتاريخ: ${draft.invoice_date}` : '',
        draft.supplier_name && !res.data.matched_supplier_id ? `مورد مقروء: ${draft.supplier_name}` : '',
        unmatched.length ? `أصناف غير مطابقة: ${unmatched.map(u => u.raw_name).join('، ')}` : '',
      ].filter(Boolean);
      if (noteBits.length) setNotes(prev => (prev ? prev + ' | ' : '') + noteBits.join(' — '));
      try {
        const codeRes = await apiClient.get(`/purchases/generate-code`);
        setPurchaseCode(codeRes.data.code);
      } catch { setPurchaseCode(''); }
      setShowNewPurchaseDialog(true);
      toast.success(language === 'ar'
        ? `تمت قراءة ${matched.length}/${(draft.items || []).length} أصناف — راجع ثم اعتمد`
        : `${matched.length}/${(draft.items || []).length} articles lus — vérifiez puis validez`);
    } catch (err) {
      toast.error(errText(err) || (language === 'ar' ? 'فشل مسح الفاتورة' : 'Échec du scan'));
    } finally {
      setScanningInvoice(false);
    }
  };

  const completePurchase = async (asDraft = false) => {
    if (cart.length === 0) {
      toast.error(language === 'ar' ? 'السلة فارغة' : 'Le panier est vide');
      return;
    }

    if (!selectedSupplier) {
      toast.error(language === 'ar' ? 'يرجى اختيار المورد' : 'Veuillez sélectionner un fournisseur');
      return;
    }

    setLoading(true);
    try {
      // Map cart items to backend schema. The backend now syncs:
      //   purchase_price ← unit_price        (always)
      //   retail_price   ← newRetailPrice    (p168 direct column → canonical field + price history)
      const itemsPayload = cart.map(it => ({
        product_id: it.product_id,
        product_name: it.product_name,
        quantity: it.quantity,
        unit_price: it.unit_price,
        total: it.total,
        retail_price: it.newRetailPrice > 0 ? it.newRetailPrice : null,  // p168+p173: سعر البيع الوحيد → retail_price + سجل الأسعار
        expiry_date: it.expiryDate || '',                                 // p168: يُنشئ دفعة صلاحية تلقائياً
        alert_days: 30,
        update_product_prices: !!it.updatePrices || it.unit_price !== it.originalPurchasePrice,
      }));
      const purchaseData = {
        supplier_id: selectedSupplier,
        items: itemsPayload,
        total: subtotal,
        paid_amount: paidAmount,
        payment_method: paymentMethod,
        payment_type: paymentType,
        notes,
        code: purchaseCode,  // كود الشراء
        confirm_stock: !asDraft,
        warehouse_id: selectedWarehouse || '',
        warehouse_name: warehouses.find(w => w.id === selectedWarehouse)?.name || ''
      };

      await apiClient.post(`/purchases`, purchaseData);
      
      const msg = paymentType === 'credit' 
        ? (language === 'ar' ? 'تم تسجيل الشراء بالدين' : 'Achat à crédit enregistré')
        : paymentType === 'partial'
        ? (language === 'ar' ? 'تم تسجيل الشراء مع دفعة جزئية' : 'Achat avec paiement partiel enregistré')
        : t.purchaseCompleted;
      
      toast.success(asDraft ? (language === 'ar' ? 'تم حفظ الفاتورة كمسودة' : 'Facture enregistrée en brouillon') : msg);
      
      // Reset
      setCart([]);
      setPaidAmount(0);
      setSelectedSupplier(null);
      setNotes('');
      setPurchaseCode('');  // Reset code
      setSelectedWarehouse('');
      setPaymentType('cash');
      setShowNewPurchaseDialog(false);
      fetchData();
    } catch (error) {
      console.error('Error completing purchase:', error);
      toast.error(errText(error) ||  t.somethingWentWrong);
    } finally {
      setLoading(false);
    }
  };

  const openPayDebtDialog = (debt) => {
    setSelectedDebt(debt);
    setDebtPaymentAmount(debt.total_debt);
    setShowPayDebtDialog(true);
  };

  const paySupplierDebt = async () => {
    if (!selectedDebt || debtPaymentAmount <= 0) return;

    setLoading(true);
    try {
      await apiClient.post(`/supplier-debts/pay`, {
        supplier_id: selectedDebt.supplier_id,
        amount: debtPaymentAmount,
        payment_method: paymentMethod
      });
      
      toast.success(language === 'ar' ? 'تم تسجيل الدفعة بنجاح' : 'Paiement enregistré avec succès');
      setShowPayDebtDialog(false);
      setSelectedDebt(null);
      setDebtPaymentAmount(0);
      fetchData();
    } catch (error) {
      console.error('Error paying debt:', error);
      toast.error(errText(error) ||  t.somethingWentWrong);
    } finally {
      setLoading(false);
    }
  };

  // Add new supplier
  const handleAddSupplier = async (createNew = false) => {
    if (!newSupplierData.name.trim()) {
      toast.error(language === 'ar' ? 'يرجى إدخال اسم المورد' : 'Veuillez entrer le nom du fournisseur');
      return;
    }

    setAddingSupplier(true);
    try {
      const response = await apiClient.post(`/suppliers`, newSupplierData);
      toast.success(language === 'ar' ? 'تمت إضافة المورد بنجاح' : 'Fournisseur ajouté avec succès');
      
      // Add to suppliers list and select it
      setSuppliers(prev => [...prev, response.data]);
      setSelectedSupplier(response.data.id);
      
      // Reset form
      setNewSupplierData({ name: '', phone: '', email: '', address: '' });
      
      if (!createNew) {
        setShowNewSupplierDialog(false);
      }
    } catch (error) {
      console.error('Error adding supplier:', error);
      toast.error(errText(error) ||  t.somethingWentWrong);
    } finally {
      setAddingSupplier(false);
    }
  };

  // p620a: quick-create a missing product from inside the purchase flow,
  // then drop it straight into the cart — ingredient by default (retail 0)
  const handleQuickAddProduct = async () => {
    if (!quickProductData.name.trim()) {
      toast.error(language === 'ar' ? 'يرجى إدخال اسم المنتج' : 'Veuillez entrer le nom du produit');
      return;
    }
    if (quickExactMatch) {
      toast.error(language === 'ar' ? `المنتج موجود مسبقًا («${quickExactMatch.name_ar || quickExactMatch.name}») — اختر الموجود بدل إنشاء مكرر` : 'Produit déjà existant');
      return;
    }
    setAddingQuickProduct(true);
    try {
      const up = parseFloat(quickProductData.purchase_price) || 0;
      const response = await apiClient.post(`/products`, {
        name_en: quickProductData.name.trim(),
        name_ar: quickProductData.name.trim(),
        purchase_price: up,
        retail_price: 0,
        quantity: 0,
        family_id: quickFamId || undefined,
      });
      if (up >= 200) {
        toast.warning(language === 'ar' ? 'أُدرج المنتج — تأكد من ضبط «الكمية» وسعر الوحدة (وليس سعر الكرتون كله) في السلة!' : 'Vérifiez la quantité');
      }
      toast.success(language === 'ar' ? 'تمت إضافة المنتج وإدراجه في الفاتورة' : 'Produit ajouté et inséré');
      setProducts(prev => [...prev, response.data]);
      addToCart(response.data);
      setQuickProductData({ name: '', purchase_price: '' });
      setShowQuickProductDialog(false);
    } catch (error) {
      console.error('Error quick-adding product:', error);
      toast.error(errText(error) || t.somethingWentWrong);
    } finally {
      setAddingQuickProduct(false);
    }
  };

  // p620b: record a (full or partial) payment on ONE invoice — office workflow
  const openPayPurchaseDialog = (purchase) => {
    setPayTargetPurchase(purchase);
    setPayPurchaseAmount(purchase.remaining);
    setPayPurchaseMethod('cash');
    setShowPayPurchaseDialog(true);
  };

  const handlePayPurchase = async () => {
    if (!payTargetPurchase || !(payPurchaseAmount > 0)) return;
    setPayingPurchase(true);
    try {
      await apiClient.post(`/purchases/${payTargetPurchase.id}/payments`, {
        amount: parseFloat(payPurchaseAmount),
        payment_method: payPurchaseMethod,
      });
      toast.success(language === 'ar' ? 'تم تسجيل الدفعة بنجاح' : 'Paiement enregistré avec succès');
      setShowPayPurchaseDialog(false);
      setPayTargetPurchase(null);
      fetchData();
    } catch (error) {
      console.error('Error paying purchase:', error);
      toast.error(errText(error) || t.somethingWentWrong);
    } finally {
      setPayingPurchase(false);
    }
  };

  // Edit purchase functions
  const openEditPurchaseDialog = (purchase) => {
    // p672: افتح نافذة التعديل الكاملة (تجلب الفاتورة كاملة من الخادم وتعدل البنود والكميات والأسعار)
    setFullEditId(purchase.id);
    setFullEditOpen(true);
  };
  const handlePickExistingQuick = (p) => {
    addToCart(p);
    setQuickProductData({ name: '', purchase_price: '' });
    setShowQuickProductDialog(false);
    toast.success(language === 'ar' ? `اخترنا المنتج الموجود «${p.name_ar || p.name}» — أُدرج في السلة` : 'Produit existant utilisé');
  };

  const handleUpdatePurchase = async () => {
    if (!editingPurchase) return;
    
    setLoading(true);
    try {
      const _token = localStorage.getItem('token');
      await apiClient.put(`/purchases/${editingPurchase.id}`, {
        paid_amount: editPaidAmount,
        notes: editNotes
      });
      
      toast.success(language === 'ar' ? 'تم تحديث المشتريات بنجاح' : 'Achat mis à jour');
      setShowEditPurchaseDialog(false);
      setEditingPurchase(null);
      fetchData();
    } catch (error) {
      console.error('Error updating purchase:', error);
      toast.error(errText(error) ||  t.somethingWentWrong);
    } finally {
      setLoading(false);
    }
  };

  // Delete purchase functions
  const confirmStockPurchase = async (purchase) => {
    try {
      await apiClient.post(`/purchases/${purchase.id}/confirm-stock`);
      toast.success(language === 'ar' ? 'تم تأكيد المخزون' : 'Stock confirmé');
      fetchData();
    } catch (_e) {
      toast.error(language === 'ar' ? 'فشل تأكيد المخزون' : 'Échec de confirmation');
    }
  };

  const reopenPurchase = async (purchase) => {
    try {
      await apiClient.post(`/purchases/${purchase.id}/reopen`);
      toast.success(language === 'ar' ? 'تمت إعادة فتح الفاتورة' : 'Facture rouverte');
      fetchData();
    } catch (_e) {
      toast.error(language === 'ar' ? 'فشل إعادة الفتح' : 'Échec de réouverture');
    }
  };

  const confirmDeletePurchase = (purchase) => {
    setPurchaseToDelete(purchase);
    setShowDeleteConfirm(true);
  };

  const handleDeletePurchase = async () => {
    if (!purchaseToDelete) return;
    
    setDeletingPurchase(true);
    try {
      await apiClient.delete(`/purchases/${purchaseToDelete.id}`);
      
      toast.success(language === 'ar' ? 'تم حذف المشتريات بنجاح' : 'Achat supprimé');
      setShowDeleteConfirm(false);
      setPurchaseToDelete(null);
      fetchData();
    } catch (error) {
      console.error('Error deleting purchase:', error);
      toast.error(errText(error) ||  t.somethingWentWrong);
    } finally {
      setDeletingPurchase(false);
    }
  };

  // View purchase details
  const viewPurchaseDetails = (purchase) => {
    setViewingPurchase(purchase);
    setShowViewPurchaseDialog(true);
  };

  const formatDate = (dateString) => {
    const date = new Date(dateString);
    return new Intl.DateTimeFormat(language === 'ar' ? 'ar-SA' : 'fr-FR', {
      year: 'numeric',
      month: 'short',
      day: 'numeric'
    }).format(date);
  };

  const getStatusBadge = (status) => {
    switch (status) {
      case 'paid':
        return <Badge className="bg-emerald-100 text-emerald-700">{t.paid}</Badge>;
      case 'partial':
        return <Badge className="bg-amber-100 text-amber-700">{t.partial}</Badge>;
      case 'unpaid':
        return <Badge variant="destructive">{t.unpaid}</Badge>;
      default:
        return <Badge>{status}</Badge>;
    }
  };

  // Calculate statistics
  const totalPurchases = purchases.reduce((sum, p) => sum + p.total, 0);
  const totalPaid = purchases.reduce((sum, p) => sum + p.paid_amount, 0);
  const safePurchases = Array.isArray(purchases) ? purchases : [];
  const totalRemaining = safePurchases.reduce((sum, p) => sum + (p.remaining || 0), 0);
  const _purchasesThisMonth = safePurchases.filter(p => {
    const purchaseDate = new Date(p.created_at);
    const now = new Date();
    return purchaseDate.getMonth() === now.getMonth() && purchaseDate.getFullYear() === now.getFullYear();
  }).length;

  const safeSuppliers = Array.isArray(suppliers) ? suppliers : [];
  const safeSupplierDebts = Array.isArray(supplierDebts) ? supplierDebts : [];
  const _selectedSupplierData = safeSuppliers.find(s => s.id === selectedSupplier);
  const supplierPreviousDebt = safeSupplierDebts.find(d => d.supplier_id === selectedSupplier)?.total_debt || 0;

  return (
    <Layout>
      <div className="space-y-6 animate-fade-in" data-testid="purchases-page">
        {/* Header */}
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold tracking-tight">{t.purchases}</h1>
            <p className="text-muted-foreground mt-1">
              {language === 'ar' ? 'إدارة المشتريات وحسابات الموردين' : 'Gestion des achats et comptes fournisseurs'}
            </p>
          </div>
          <div className="flex gap-2 items-center">
            {/* p630: مشتريات اليوم الحالي — تحديث تلقائي كل 24 ساعة */}
            <Button
              variant={todayOnly ? 'default' : 'outline'}
              onClick={() => setTodayOnly(v => !v)}
              className="gap-2"
              data-testid="today-purchases-btn"
              title={language === 'ar' ? 'مشتريات اليوم الحالي — تحديث تلقائي كل 24 ساعة' : "Achats d'aujourd'hui — actualisation auto toutes les 24h"}
            >
              <CalendarClock className="h-5 w-5" />
              {language === 'ar' ? 'مشتريات اليوم' : "Aujourd'hui"}
              <Badge variant={todayOnly ? 'secondary' : 'outline'} className="ms-1" data-testid="today-purchases-count">{todayCount}</Badge>
            </Button>
            <ExportPrintButtons
              data={displayPurchases.map(p => ({
                code: p.code || '-',
                supplier: p.supplier_name || '-',
                total: p.total?.toFixed(2) || '0',
                paid: p.paid_amount?.toFixed(2) || '0',
                remaining: p.remaining?.toFixed(2) || '0',
                status: p.status === 'paid' ? (language === 'ar' ? 'مدفوع' : 'Payé') : 
                        p.status === 'partial' ? (language === 'ar' ? 'جزئي' : 'Partiel') : 
                        (language === 'ar' ? 'غير مدفوع' : 'Impayé'),
                date: formatDate(p.created_at)
              }))}
              columns={[
                { key: 'code', label: language === 'ar' ? 'الكود' : 'Code' },
                { key: 'supplier', label: language === 'ar' ? 'المورد' : 'Fournisseur' },
                { key: 'total', label: language === 'ar' ? 'الإجمالي' : 'Total' },
                { key: 'paid', label: language === 'ar' ? 'المدفوع' : 'Payé' },
                { key: 'remaining', label: language === 'ar' ? 'الباقي' : 'Restant' },
                { key: 'status', label: language === 'ar' ? 'الحالة' : 'Statut' },
                { key: 'date', label: language === 'ar' ? 'التاريخ' : 'Date' }
              ]}
              filename={`purchases_${new Date().toISOString().split('T')[0]}`}
              title={language === 'ar' ? 'سجل المشتريات' : 'Historique des Achats'}
              language={language}
            />
            <Button onClick={async () => {
              // Generate purchase code
              try {
                const response = await apiClient.get(`/purchases/generate-code`);
                setPurchaseCode(response.data.code);
              } catch (_error) {
                setPurchaseCode('');
              }
              setShowNewPurchaseDialog(true);
            }} className="gap-2" data-testid="new-purchase-btn">
              <Plus className="h-5 w-5" />
              {t.newPurchase}
            </Button>
            <input ref={invoiceScanRef} type="file" accept="image/*" capture="environment" onChange={handleInvoiceScan} className="hidden" />
            <Button
              variant="outline"
              onClick={() => invoiceScanRef.current?.click()}
              disabled={scanningInvoice}
              className="gap-2"
              data-testid="scan-invoice-btn"
              title={language === 'ar' ? 'مسح فاتورة الشراء بكاميرا الهاتف' : 'Scanner la facture avec la caméra'}
            >
              {scanningInvoice ? <Loader2 className="h-5 w-5 animate-spin" /> : <ScanLine className="h-5 w-5" />}
              {language === 'ar' ? (scanningInvoice ? 'جارٍ القراءة...' : 'مسح فاتورة') : 'Scanner facture'}
            </Button>
          </div>
        </div>

        {/* Statistics Cards */}
        <PurchaseStats
          totalPurchases={totalPurchases}
          totalPaid={totalPaid}
          totalRemaining={totalRemaining}
          supplierDebtsCount={supplierDebts.length}
          t={t}
          language={language}
        />

        {/* Tabs */}
        <Tabs value={activeTab} onValueChange={setActiveTab}>
          <TabsList className="grid w-full max-w-md grid-cols-2">
            <TabsTrigger value="purchases" className="gap-2">
              <Receipt className="h-4 w-4" />
              {language === 'ar' ? 'سجل المشتريات' : 'Historique'}
            </TabsTrigger>
            <TabsTrigger value="debts" className="gap-2">
              <AlertCircle className="h-4 w-4" />
              {language === 'ar' ? 'حسابات الموردين' : 'Comptes'}
              {totalRemaining > 0 && (
                <Badge variant="destructive" className="ms-1">{supplierDebts.length}</Badge>
              )}
            </TabsTrigger>
          </TabsList>

          {/* Purchases History Tab */}
          <TabsContent value="purchases">
            {isManager && pendingCancelCount > 0 && (
              <div className="mb-3 rounded-xl border border-amber-300 bg-amber-50 p-3 flex items-center justify-between flex-wrap gap-2" data-testid="pending-cancel-banner">
                <p className="text-sm font-bold text-amber-900">
                  {language === 'ar' ? `لديك ${pendingCancelCount} طلب إلغاء مشتريات بانتظار قرارك — العامل لا يستطيع الإلغاء بنفسه.` : `${pendingCancelCount} demande(s) d'annulation en attente`}
                </p>
                <Button size="sm" variant={pendingOnly ? 'default' : 'outline'} onClick={() => setPendingOnly(v => !v)} data-testid="toggle-pending-cancel-btn">
                  {pendingOnly ? (language === 'ar' ? 'عرض كل المشتريات' : 'Tout afficher') : (language === 'ar' ? 'عرض طلبات الإلغاء فقط' : 'Filtrer')}
                </Button>
              </div>
            )}
            <PurchaseHistoryTab
              purchases={displayPurchases}
              formatDate={formatDate}
              getStatusBadge={getStatusBadge}
              viewPurchaseDetails={viewPurchaseDetails}
              openEditPurchaseDialog={openEditPurchaseDialog}
              confirmDeletePurchase={confirmDeletePurchase}
              confirmStockPurchase={confirmStockPurchase}
              reopenPurchase={reopenPurchase}
              openLandedCosts={setLandedPurchase}
              openPayPurchaseDialog={openPayPurchaseDialog}
              t={t}
              language={language}
              isManager={isManager}
              refreshPurchases={fetchData}
            />
          </TabsContent>

          {/* Supplier Debts Tab */}
          <TabsContent value="debts">
            <SupplierDebtsTab
              supplierDebts={supplierDebts}
              openPayDebtDialog={openPayDebtDialog}
              t={t}
              language={language}
            />
          </TabsContent>
        </Tabs>

        {/* Dialogs */}
        <PurchaseDialogs
          showNewPurchaseDialog={showNewPurchaseDialog} setShowNewPurchaseDialog={setShowNewPurchaseDialog}
          purchaseCode={purchaseCode} searchQuery={searchQuery} setSearchQuery={setSearchQuery}
          searchInputRef={searchInputRef} filteredProducts={filteredProducts} addToCart={addToCart}
          showFinalProducts={showFinalProducts} setShowFinalProducts={setShowFinalProducts}
          suppliers={suppliers} selectedSupplier={selectedSupplier} setSelectedSupplier={setSelectedSupplier}
          warehouses={warehouses} selectedWarehouse={selectedWarehouse} setSelectedWarehouse={setSelectedWarehouse}
          setShowNewSupplierDialog={setShowNewSupplierDialog} supplierPreviousDebt={supplierPreviousDebt}
          cart={cart} updatePrice={updatePrice} updateQuantity={updateQuantity} setQuantity={setQuantity}
          removeFromCart={removeFromCart} openEditPricesDialog={openEditPricesDialog}
          patchCartItem={patchCartItem}
          subtotal={subtotal} paymentType={paymentType} setPaymentType={setPaymentType}
          paidAmount={paidAmount} setPaidAmount={setPaidAmount}
          paymentMethod={paymentMethod} setPaymentMethod={setPaymentMethod}
          notes={notes} setNotes={setNotes} loading={loading} completePurchase={completePurchase}
          showPayDebtDialog={showPayDebtDialog} setShowPayDebtDialog={setShowPayDebtDialog}
          selectedDebt={selectedDebt} debtPaymentAmount={debtPaymentAmount}
          setDebtPaymentAmount={setDebtPaymentAmount} paySupplierDebt={paySupplierDebt}
          showNewSupplierDialog={showNewSupplierDialog} newSupplierData={newSupplierData}
          setNewSupplierData={setNewSupplierData} addingSupplier={addingSupplier}
          handleAddSupplier={handleAddSupplier}
          showQuickProductDialog={showQuickProductDialog} setShowQuickProductDialog={setShowQuickProductDialog}
          quickProductData={quickProductData} setQuickProductData={setQuickProductData}
          addingQuickProduct={addingQuickProduct} handleQuickAddProduct={handleQuickAddProduct}
          productFamilies={productFamilies} quickFamId={quickFamId} setQuickFamId={setQuickFamId}
          quickMatches={quickMatches} quickExactMatch={quickExactMatch} onPickExistingQuick={handlePickExistingQuick}
          showPayPurchaseDialog={showPayPurchaseDialog} setShowPayPurchaseDialog={setShowPayPurchaseDialog}
          payTargetPurchase={payTargetPurchase} payPurchaseAmount={payPurchaseAmount}
          setPayPurchaseAmount={setPayPurchaseAmount} payPurchaseMethod={payPurchaseMethod}
          setPayPurchaseMethod={setPayPurchaseMethod} payingPurchase={payingPurchase}
          handlePayPurchase={handlePayPurchase}
          showEditPricesDialog={showEditPricesDialog} setShowEditPricesDialog={setShowEditPricesDialog}
          editingProduct={editingProduct} editPricesData={editPricesData}
          setEditPricesData={setEditPricesData} handlePurchasePriceChange={handlePurchasePriceChange}
          handleMarginChange={handleMarginChange} handleImageUpload={handleImageUpload}
          imageInputRef={imageInputRef} uploadingImage={uploadingImage} saveEditedPrices={saveEditedPrices}
          showEditPurchaseDialog={false} setShowEditPurchaseDialog={setShowEditPurchaseDialog}
          editingPurchase={editingPurchase} editPaidAmount={editPaidAmount}
          setEditPaidAmount={setEditPaidAmount} editNotes={editNotes} setEditNotes={setEditNotes}
          handleUpdatePurchase={handleUpdatePurchase}
          showViewPurchaseDialog={showViewPurchaseDialog} setShowViewPurchaseDialog={setShowViewPurchaseDialog}
          viewingPurchase={viewingPurchase}
          showDeleteConfirm={showDeleteConfirm} setShowDeleteConfirm={setShowDeleteConfirm}
          purchaseToDelete={purchaseToDelete} deletingPurchase={deletingPurchase}
          handleDeletePurchase={handleDeletePurchase}
          language={language} isRTL={isRTL} t={t} formatDate={formatDate} getStatusBadge={getStatusBadge}
        />
        <FullEditPurchaseDialog
          open={fullEditOpen}
          purchaseId={fullEditId}
          onOpenChange={setFullEditOpen}
          products={products}
          suppliers={suppliers}
          onSaved={() => fetchData()}
          language={language}
        />
        <LandedCostsDialog
          purchase={landedPurchase}
          onClose={() => setLandedPurchase(null)}
          onChanged={fetchData}
          language={language} t={t}
        />
      </div>
    </Layout>
  );
}


