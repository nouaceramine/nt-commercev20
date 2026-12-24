import { useState, useEffect, useRef } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import apiClient from '../lib/apiClient';
import { toast } from 'sonner';
import { useLanguage } from '../contexts/LanguageContext';
import { useAuth } from '../contexts/AuthContext';
import { useTheme } from '../contexts/ThemeContext';
import { NotificationBell } from './NotificationBell';
import { Button } from './ui/button';
import { Badge as _Badge } from './ui/badge';
import { SidebarReorder } from './SidebarReorder';
import { MobileBottomBar } from './MobileBottomBar';
import { 
  LayoutDashboard,
  Megaphone as _Megaphone,
  Package, 
  PlusCircle as _PlusCircle,
  LogOut, 
  Menu, 
  X,
  Search as _Search,
  Building2,
  Globe,
  Gift,
  HandCoins,
  Inbox,
  Link2 as _Link2,
  BookOpen,
  Shield,
  Users,
  ShoppingCart,
  Truck,
  Receipt,
  Wallet,
  Bell,
  Key,
  Smartphone,
  FolderTree,
  CreditCard,
  Settings,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  ChevronsDown,
  ChevronsUp,
  GripVertical,
  PanelLeftClose as _PanelLeftClose,
  PanelLeft as _PanelLeft,
  DollarSign,
  ShoppingBag,
  BarChart3,
  Warehouse,
  ClipboardList,
  QrCode,
  Clock,
  Store,
  Zap,
  Award,
  Moon,
  Sun,
  Wrench,
  Download,
  Sparkles,
  History,
  CalendarClock,
  Building,
  Mail,
  MessageSquare,
  Coins,
  FileText,
  Landmark,
  Bot,
  PackageX,
  Database,
  CheckSquare,
  MessageCircle,
  FileSpreadsheet,
  CircuitBoard,
  Tv,
  Boxes,
  Calendar,
  Activity,
  Handshake,
  ArrowLeft,
  ArrowRight,
  KeyRound, Factory, Percent, LifeBuoy, Cctv, ChefHat, UtensilsCrossed, Bike, Cpu, Network,
  PackagePlus,
  CalendarCheck, ShieldCheck, Fingerprint, Printer } from 'lucide-react';
import { UnifiedSearch } from './UnifiedSearch';
import { GlobalSearchModal } from './GlobalSearchModal';
import { defaultMenuSections } from '../config/sidebarMenu';

// Helper function to determine AI context based on current page
const _getAIContext = (pathname) => {
  if (pathname.includes('/pos') || pathname.includes('/sales')) return 'sales';
  if (pathname.includes('/products') || pathname.includes('/inventory') || pathname.includes('/warehouses')) return 'inventory';
  if (pathname.includes('/customers')) return 'customers';
  if (pathname.includes('/reports') || pathname.includes('/analytics')) return 'reports';
  if (pathname.includes('/suppliers') || pathname.includes('/purchases')) return 'suppliers';
  return 'general';
};

// Icon mapping for dynamic sidebar
const iconMap = {
  LayoutDashboard, Package, ShoppingCart, Truck, Users, CreditCard, Wallet,
  BarChart3, Settings, Bell, Wrench, Receipt, FolderTree, Warehouse,
  ClipboardList, QrCode, DollarSign, ShoppingBag, Clock, Smartphone, Store, Shield, Key, Award, Zap, Mail, Bot, Cctv,
  PackageX, Database, CheckSquare, MessageCircle, Download, Tv, Boxes
};

export const Layout = ({ children }) => {
  const { t, language, toggleLanguage, isRTL } = useLanguage();
  // Get user type and features
  const { user, logout, isAdmin, isSuperAdmin, isEffectiveSuperAdmin, isImpersonating, stopImpersonation, isTenant, isCashier, isCook, isFeatureEnabled } = useAuth();
  // p583: restaurant/pizzeria sector — simplified sidebar + restaurant POS replaces the general POS
  const isRestoSector = ['restaurant', 'pizzeria'].includes(((user && user.business_type) || '').toLowerCase());
  const posPath = isRestoSector ? '/restaurant-pos' : '/pos';
  // p56: subscription / trial expiry notice for tenants
  const subEnd = user && user.subscription_ends_at ? new Date(user.subscription_ends_at) : null;
  const subDaysLeft = subEnd && !isNaN(subEnd.getTime()) ? Math.ceil((subEnd.getTime() - Date.now()) / 86400000) : null;
  const showSubBanner = Boolean(isTenant) && subDaysLeft !== null && subDaysLeft <= 7;
  const subExpired = subDaysLeft !== null && subDaysLeft <= 0;
  const { isDark, toggleTheme } = useTheme();
  const location = useLocation();
  const navigate = useNavigate();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    const saved = localStorage.getItem('sidebarCollapsed');
    // Default to collapsed (true) if no saved preference
    return saved !== null ? saved === 'true' : true;
  });
  // p104: icons-only mode is desktop-only — the mobile drawer always shows labels
  const [isDesktop, setIsDesktop] = useState(() => window.matchMedia('(min-width: 768px)').matches);
  useEffect(() => {
    const mq = window.matchMedia('(min-width: 768px)');
    const onChange = (e) => setIsDesktop(e.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);
  const collapsed = sidebarCollapsed && isDesktop;
  const [expandedSections, setExpandedSections] = useState(() => {
    const saved = localStorage.getItem('expandedSections');
    return saved ? JSON.parse(saved) : ['الرئيسية', 'Accueil'];
  });
  const [_notifications, setNotifications] = useState([]);
  const [_showNotifications, _setShowNotifications] = useState(false);
  const [deferredPrompt, setDeferredPrompt] = useState(null);
  const [_showInstallBtn, setShowInstallBtn] = useState(false);
  const [customSidebarOrder, setCustomSidebarOrder] = useState(null);
  const [reorderMode, setReorderMode] = useState(false);
  const [branding, setBranding] = useState({ name: '', logo_url: '' });
  const [lowStockCount, setLowStockCount] = useState(0);
  const [showGlobalSearch, setShowGlobalSearch] = useState(false);
  const navRef = useRef(null);

  // ── طلبات المتجر: شارة العدد + تنبيه صوتي عند وصول طلب جديد ──
  const [pendingStoreOrders, setPendingStoreOrders] = useState(0);
  const pendingOrdersRef = useRef(null);
  useEffect(() => {
    // p544: skip the ecom order poll entirely when the store feature is off —
    // otherwise /store/orders 403'd every 30s and the global red toast looped
    if (!isFeatureEnabled('ecommerce_hub')) return;
    const playBeep = () => {
      try {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        const ctx = new Ctx();
        [0, 0.22].forEach((delay) => {
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.type = 'sine';
          osc.frequency.value = 880;
          const t0 = ctx.currentTime + delay;
          gain.gain.setValueAtTime(0.0001, t0);
          gain.gain.exponentialRampToValueAtTime(0.3, t0 + 0.03);
          gain.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.18);
          osc.start(t0);
          osc.stop(t0 + 0.2);
        });
      } catch { /* المتصفح يمنع الصوت قبل تفاعل المستخدم */ }
    };
    const tick = async () => {
      try {
        const res = await apiClient.get('/store/orders');
        const pending = (Array.isArray(res.data) ? res.data : []).filter(o => o.status === 'pending').length;
        if (pendingOrdersRef.current !== null && pending > pendingOrdersRef.current) {
          playBeep();
          toast.success('🛍️ طلب جديد من المتجر الإلكتروني!', {
            duration: 8000,
            action: { label: language === 'ar' ? 'عرض' : 'Voir', onClick: () => navigate('/ecom-hub') },
          });
        }
        pendingOrdersRef.current = pending;
        setPendingStoreOrders(pending);
      } catch { /* صامت */ }
    };
    tick();
    const timer = setInterval(tick, 30000);
    return () => clearInterval(timer);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Fetch tenant branding (custom logo + name)
  useEffect(() => {
    const fetchBranding = async () => {
      try {
        const res = await apiClient.get('/settings/tenant-branding');
        setBranding({ name: res.data?.name || '', logo_url: res.data?.logo_url || '' });
      } catch (_e) {
        // keep defaults
      }
    };
    fetchBranding();
    const onUpdate = () => fetchBranding();
    window.addEventListener('branding-updated', onUpdate);
    return () => window.removeEventListener('branding-updated', onUpdate);
  }, []);

  const brandName = branding.name || user?.company_name || t.appName;
  const brandLogo = branding.logo_url;

  // Listen for PWA install prompt
  useEffect(() => {
    const handler = (e) => {
      e.preventDefault();
      setDeferredPrompt(e);
      setShowInstallBtn(true);
    };
    window.addEventListener('beforeinstallprompt', handler);
    
    // Check if app is already installed
    if (window.matchMedia('(display-mode: standalone)').matches) {
      setShowInstallBtn(false);
    }
    
    return () => window.removeEventListener('beforeinstallprompt', handler);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Low-stock count + Ctrl+K listener
  useEffect(() => {
    // Fetch low-stock count
    const fetchLowStock = async () => {
      try {
        const res = await apiClient.get('/products/alerts/low-stock');
        setLowStockCount((res.data || []).length);
      } catch {
        try {
          const r2 = await apiClient.get('/stats');
          setLowStockCount(r2.data?.low_stock_count || 0);
        } catch {}
      }
    };
    fetchLowStock();

    // Ctrl+K global search
    const handleKeyDown = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
        e.preventDefault();
        setShowGlobalSearch(prev => !prev);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Fetch custom sidebar order
  useEffect(() => {
    const fetchSidebarOrder = async () => {
      try {
        const token = localStorage.getItem('token');
        if (!token) return;
        if (isSuperAdmin) return;
        
        const response = await apiClient.get(`/settings/sidebar-order`);
        
        if (response.data.sidebar_order && Array.isArray(response.data.sidebar_order) && response.data.sidebar_order.length > 0) {
          if (response.data.sidebar_order[0].items) {
            setCustomSidebarOrder(response.data.sidebar_order);
          }
        }
      } catch (error) {
        console.error('Error fetching sidebar order:', error);
      }
    };
    
    fetchSidebarOrder();
    
    // Listen for sidebar order changes from settings page
    const handleSidebarOrderChange = () => fetchSidebarOrder();
    window.addEventListener('sidebarOrderChanged', handleSidebarOrderChange);
    
    return () => window.removeEventListener('sidebarOrderChanged', handleSidebarOrderChange);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // p628: أيقونة تحميل برنامج الطابعة (وكيل المطبخ) في الشريط العلوي — تحميل مباشر دون تثبيت التطبيق
  const handleAgentDownload = async () => {
    try {
      const ar = await apiClient.get('/kitchen-print/agent/installer', { responseType: 'blob' });
      const aurl = URL.createObjectURL(ar.data);
      const a = document.createElement('a');
      a.href = aurl;
      a.download = 'agent-installer.bat';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(aurl), 8000);
      toast.success(language === 'ar'
        ? 'تم تحميل مثبّت وكيل الطابعة — شغّله مرة واحدة فيعمل مخفيًا'
        : 'Assistant imprimante telecharge');
    } catch (_e) {
      toast.error(language === 'ar' ? 'لا يوجد وكيل طابعة مهيأ لهذا الحساب' : 'Aucun agent imprimante configure');
    }
  };

  const handleInstallClick = async () => {
    // p625: مع تثبيت التطبيق ننزّل أيضًا مثبّت وكيل طابعة المطبخ — يعمل مخفيًا مع أيقونة بجانب الساعة
    try {
      const ar = await apiClient.get('/kitchen-print/agent/installer', { responseType: 'blob' });
      const aurl = URL.createObjectURL(ar.data);
      const a = document.createElement('a');
      a.href = aurl;
      a.download = 'agent-installer.bat';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(aurl), 8000);
      toast.info(language === 'ar'
        ? 'نزّلنا أيضًا مثبّت وكيل الطابعة — شغّله مرة واحدة فيعمل مخفيًا وتظهر أيقونته بجانب الساعة'
        : 'Assistant imprimante telecharge — lancez-le une fois');
    } catch (_e) { /* لا وكيل مهيأ لهذا الحساب — تجاهل بصمت */ }
    if (deferredPrompt) {
      // If we have native prompt, use it
      deferredPrompt.prompt();
      const { outcome } = await deferredPrompt.userChoice;
      if (outcome === 'accepted') {
        setShowInstallBtn(false);
      }
      setDeferredPrompt(null);
    } else {
      // Show manual instructions
      const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent);
      const isAndroid = /Android/.test(navigator.userAgent);
      
      if (isIOS) {
        toast.info(language === 'ar' 
          ? 'اضغط على زر المشاركة ثم "إضافة إلى الشاشة الرئيسية"'
          : 'Appuyez sur Partager puis "Ajouter à l\'écran d\'accueil"'
        );
      } else if (isAndroid) {
        toast.info(language === 'ar'
          ? 'اضغط على القائمة ⋮ ثم "إضافة إلى الشاشة الرئيسية"'
          : 'Appuyez sur le menu ⋮ puis "Ajouter à l\'écran d\'accueil"'
        );
      } else {
        toast.info(language === 'ar'
          ? 'يمكنك تثبيت التطبيق من إعدادات المتصفح'
          : 'Vous pouvez installer l\'app depuis les paramètres du navigateur'
        );
      }
    }
  };


  const toggleSection = (sectionTitle) => {
    setExpandedSections(prev => {
      const newExpanded = prev.includes(sectionTitle)
        ? prev.filter(s => s !== sectionTitle)
        : [...prev, sectionTitle];
      localStorage.setItem('expandedSections', JSON.stringify(newExpanded));
      return newExpanded;
    });
  };

  const fetchNotifications = async () => {
    if (isSuperAdmin) return;
    try {
      // Generate automatic notifications first
      await apiClient.post(`/notifications/generate`).catch(() => {});
      // Then fetch all notifications
      const response = await apiClient.get(`/notifications`);
      setNotifications(response.data);
    } catch (error) {
      console.error('Error fetching notifications:', error);
    }
  };

  useEffect(() => {
    fetchNotifications();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    localStorage.setItem('sidebarCollapsed', sidebarCollapsed);
  }, [sidebarCollapsed]);

  const _markAllRead = async () => {
    try {
      await apiClient.put(`/notifications/read-all`);
      setNotifications([]);
    } catch (error) {
      console.error('Error marking notifications:', error);
    }
  };

  const handleLogout = () => {
    logout();
    navigate('/login');
  };

  // Super Admin sees only SaaS management
  const superAdminNavSections = [
    {
      id: 'saas',
      title: 'NT Commerce',
      icon: Building,
      items: [
        { path: '/saas-admin', icon: LayoutDashboard, label: language === 'ar' ? 'لوحة المراقبة' : 'Tableau de monitoring' },
      ]
    },
    {
      id: 'saas-management',
      title: language === 'ar' ? 'إدارة SaaS' : 'Gestion SaaS',
      icon: Building,
      items: [
        { path: '/saas-admin/subscribers',         icon: Users,         label: language === 'ar' ? 'المشتركين' : 'Abonnés' },
        { path: '/saas-admin/agents',              icon: Truck,         label: language === 'ar' ? 'الوكلاء' : 'Agents' },
        { path: '/saas-admin/plans',               icon: Package,       label: language === 'ar' ? 'الخطط' : 'Plans' },
        { path: '/saas-admin/payments',            icon: CreditCard,    label: language === 'ar' ? 'المدفوعات' : 'Paiements' },
        { path: '/saas-admin/tenant-debts',        icon: Receipt,       label: language === 'ar' ? 'ديون التجار' : 'Dettes locataires' },
        { path: '/saas-admin/withdrawals',         icon: DollarSign,    label: language === 'ar' ? 'طلبات السحب' : 'Demandes retrait' },
        { path: '/saas-admin/support',           icon: LifeBuoy,      label: language === 'ar' ? 'تذاكر الدعم' : 'Tickets support' },
      ]
    },
    {
      id: 'saas-catalog',
      title: language === 'ar' ? 'كتالوج المنصّة' : 'Catalogue plateforme',
      icon: Boxes,
      items: [
        { path: '/saas-admin/platform-catalog',    icon: Tv,            label: language === 'ar' ? 'كتالوج IPTV' : 'Catalogue IPTV' },
        { path: '/saas-admin/recharge-mgmt',       icon: Smartphone,    label: language === 'ar' ? 'شحن الجوال' : 'Recharge mobile' },
        { path: '/saas-admin/supplier',            icon: Package,       label: language === 'ar' ? 'المنصة كمورد' : 'Plateforme fournisseur' },
        { path: '/saas-admin/default-pos-shortcuts', icon: LayoutDashboard, label: language === 'ar' ? 'اختصارات POS' : 'Raccourcis POS' },
      ]
    },
    {
      id: 'saas-reports',
      title: language === 'ar' ? 'التقارير والتدقيق' : 'Rapports & Audit',
      icon: BarChart3,
      items: [
        { path: '/saas-admin/finance',             icon: DollarSign,    label: language === 'ar' ? 'التقارير المالية' : 'Rapports financiers' },
        { path: '/saas-admin/audit-timeline',      icon: Clock,         label: language === 'ar' ? 'سجل التدقيق' : 'Journal audit' },
        { path: '/saas-admin/id-audit',            icon: Fingerprint,   label: language === 'ar' ? 'تدقيق الهويات' : 'Audit ID' },
        { path: '/saas-admin/impersonation-logs',  icon: Shield,        label: language === 'ar' ? 'سجل الانتحال' : 'Journal impersonation' },
        { path: '/saas-admin/alerts',              icon: Bell,          label: language === 'ar' ? 'سجل الأخطاء' : 'Alertes' },
        { path: '/saas-admin/autoheal',            icon: Activity,      label: language === 'ar' ? 'الإصلاح الذاتي' : 'AutoHeal' },
        { path: '/system-updates',                 icon: Bell,          label: language === 'ar' ? 'تحديثات النظام' : 'Mises à jour' },
        { path: '/saas-admin/system-logs',         icon: FileText,      label: language === 'ar' ? 'سجل النظام' : 'Journal système' },
      ]
    },
    {
      id: 'saas-system',
      title: language === 'ar' ? 'النظام' : 'Système',
      icon: Settings,
      items: [
        { path: '/saas-admin/ai-assistant',        icon: Bot,           label: language === 'ar' ? 'المساعد الذكي' : 'Assistant IA' },
        { path: '/saas-admin/databases',           icon: Database,      label: language === 'ar' ? 'قواعد البيانات' : 'Bases données' },
        { path: '/saas-admin/feature-flags',       icon: Shield,        label: language === 'ar' ? 'إدارة الميزات' : 'Feature Flags' },
        { path: '/saas-admin/event-bus',           icon: Zap,           label: language === 'ar' ? 'ناقل الأحداث' : 'Event Bus' },
        { path: '/saas-admin/modules',           icon: Cpu,           label: language === 'ar' ? 'اللوحة الأم للوحدات' : 'Modules board' },  // p346
        { path: '/saas-admin/org-tree',          icon: Network,       label: language === 'ar' ? 'شجرة الوحدات' : 'Arbre modules' },  // p345
        { path: '/saas-admin/email-settings',      icon: Mail,          label: language === 'ar' ? 'إعدادات البريد' : 'Email & Resend' },
        { path: '/saas-admin/data-browser',       icon: Database,      label: language === 'ar' ? 'متصفح البيانات' : 'Explorateur' },
        { path: '/security-dashboard',             icon: Shield,        label: language === 'ar' ? 'لوحة الأمان' : 'Sécurité' },
        { path: '/backup-system',                  icon: Database,      label: language === 'ar' ? 'النسخ الاحتياطي' : 'Sauvegardes' },
        { path: '/data-import-export',             icon: FileSpreadsheet, label: language === 'ar' ? 'استيراد/تصدير' : 'Import/Export' },
        { path: '/wallet-management',              icon: Wallet,        label: language === 'ar' ? 'المحافظ' : 'Portefeuilles' },
        { path: '/payments',                       icon: CreditCard,    label: language === 'ar' ? 'المدفوعات (محفظة)' : 'Paiements wallet' },
        { path: '/motherboard',                    icon: CircuitBoard,  label: language === 'ar' ? 'اللوحة الأم' : 'Carte mère' },
      ]
    }
  ];

  // Default nav sections for Tenants and regular users
  // Reorganized into 15 clear sections (by main heading)
  const tenantNavSections = [
    {
      id: 'home',
      featureKey: null,
      title: language === 'ar' ? 'الرئيسية' : 'Accueil',
      icon: LayoutDashboard,
      items: [
        { path: '/', icon: LayoutDashboard, label: t.dashboard },
        { path: '/manager', icon: Smartphone, label: language === 'ar' ? 'لوحة المدير' : 'Manager' },  // M11
      ]
    },
    // p620: إدارة العملاء العقارية — قسم مستقل بميزة opt-in يفعّلها السوبر أدمن (M13)
    {
      id: 'real-estate-crm',
      featureKey: 'real_estate_crm',
      title: language === 'ar' ? 'إدارة العملاء العقارية' : 'CRM immobilier',
      icon: Building2,
      items: [
        { path: '/crm', icon: Building2, label: language === 'ar' ? 'إدارة العملاء العقارية' : 'CRM immobilier' },
      ]
    },
    {
      id: 'customers',
      featureKey: 'customers',
      title: language === 'ar' ? 'الزبائن' : 'Clients',
      icon: Users,
      items: [
        { path: '/customers', icon: Users, label: t.customers, subFeature: 'customer_list' },
        { path: '/customer-families', icon: FolderTree, label: language === 'ar' ? 'عائلات الزبائن' : 'Familles clients', subFeature: 'customer_families' },
        { path: '/customer-debts', icon: CreditCard, label: t.customerDebts, subFeature: 'customer_debts', featureKey: 'credit_sales' },
        ...(isAdmin ? [
          { path: '/loyalty', icon: Award, label: language === 'ar' ? 'الولاء' : 'Fidélité', featureKey: 'loyalty_points' },  // p530-D1
        ] : [])
      ]
    },
    {
      id: 'products',
      featureKey: 'inventory',
      title: language === 'ar' ? 'المنتجات' : 'Produits',
      icon: Package,
      items: [
        { path: '/products', icon: Package, label: t.products, subFeature: 'products' },
        { path: '/product-families', icon: FolderTree, label: t.productFamilies, subFeature: 'categories' },
        { path: '/warehouses', icon: Warehouse, label: language === 'ar' ? 'المخازن' : 'Entrepôts', subFeature: 'warehouses' },
        { path: '/inventory-count', icon: ClipboardList, label: language === 'ar' ? 'جرد المخزون' : 'Inventaire', subFeature: 'inventory_count' },
        { path: '/barcode-print', icon: QrCode, label: language === 'ar' ? 'الباركود' : 'Codes-barres', subFeature: 'barcode', featureKey: 'barcode' },
        { path: '/bulk-price-update', icon: DollarSign, label: t.bulkPriceUpdate },
        { path: '/price-history', icon: History, label: language === 'ar' ? 'سجل الأسعار' : 'Historique prix' },
        { path: '/expiry-report', icon: CalendarClock, label: language === 'ar' ? 'انتهاء الصلاحية' : 'Expirations' },
        { path: '/defective-goods', icon: PackageX, label: language === 'ar' ? 'بضائع معيبة' : 'Défectueux' },
      ]
    },
    {
      id: 'purchases',
      featureKey: 'purchases',
      title: language === 'ar' ? 'المشتريات' : 'Achats',
      icon: ShoppingBag,
      items: [
        { path: '/purchases', icon: ShoppingBag, label: t.purchases, subFeature: 'purchase_orders' },
        { path: '/auto-reorder', icon: PackagePlus, label: language === 'ar' ? 'إعادة الطلب التلقائي' : 'Réassort auto' },  // M5
        { path: '/suppliers', icon: Truck, label: t.suppliers, subFeature: 'suppliers' },
        { path: '/supplier-families', icon: FolderTree, label: language === 'ar' ? 'عائلات الموردين' : 'Familles fournisseurs' },
        { path: '/supplier-tracking', icon: Truck, label: language === 'ar' ? 'تتبع الموردين' : 'Suivi fournisseurs' },
      ]
    },
    {
      id: 'sales',
      featureKey: null,
      title: language === 'ar' ? 'المبيعات' : 'Ventes',
      icon: ShoppingCart,
      items: [
        { path: '/pos', icon: ShoppingCart, label: t.pos, subFeature: 'pos', featureKey: 'pos' },
        { path: '/sales', icon: Receipt, label: t.sales, subFeature: 'invoices' },
        { path: '/quotations', icon: FileText, label: language === 'ar' ? 'عروض الأسعار' : 'Devis' },  // M1
        { path: '/gift-cards', icon: Gift, label: language === 'ar' ? 'بطاقات الهدايا' : 'Cartes cadeaux' },  // M2
        { path: '/fixed-assets', icon: Building2, label: language === 'ar' ? 'الأصول الثابتة' : 'Immobilisations' },  // M3
        { path: '/cod-settlements', icon: HandCoins, label: language === 'ar' ? 'مصالحة COD' : 'Règlements COD' },  // M4
          { path: '/van-sales', icon: Truck, label: language === 'ar' ? 'البيع المتجول' : 'Vente ambulante' },  // M9
        { path: '/installments', icon: CreditCard, label: language === 'ar' ? 'الأقساط' : 'Versements' },
        { path: '/daily-sessions', icon: Clock, label: language === 'ar' ? 'حصص البيع' : 'Sessions' },
        { path: '/daily-report', icon: Calendar, label: language === 'ar' ? 'التقرير اليومي' : 'Rapport Journalier' },
        { path: '/sales/advanced-report', icon: BarChart3, label: language === 'ar' ? 'تقارير المبيعات' : 'Rapports ventes' },
        { path: '/reports', icon: BarChart3, label: t.reports, subFeature: 'sales_reports', featureKey: 'reports' },
        { path: '/analytics', icon: BarChart3, label: language === 'ar' ? 'إحصائيات متقدمة' : 'Analyses', subFeature: 'financial_reports', featureKey: 'reports' },
        { path: '/smart-reports', icon: Sparkles, label: language === 'ar' ? 'تقارير ذكية' : 'Rapports IA', subFeature: 'smart_reports', featureKey: 'reports' },
        { path: '/auto-reports', icon: Calendar, label: language === 'ar' ? 'التقارير التلقائية' : 'Rapports auto', featureKey: 'reports' },
        { path: '/commissions', icon: Percent, label: language === 'ar' ? 'العمولات' : 'Commissions', featureKey: 'reports' },  // p221
        { path: '/marketplace', icon: Globe, label: language === 'ar' ? 'السوق الموحد' : 'Marché' },  // p227
      ]
    },
    {
      id: 'rental',
      featureKey: 'rental',
      title: language === 'ar' ? 'الكراء' : 'Location',
      icon: KeyRound,
      items: [
        { path: '/rentals', icon: KeyRound, label: language === 'ar' ? 'الكراء' : 'Location' },
      ]
    },
    {
      id: 'production',
      featureKey: 'production',
      title: language === 'ar' ? 'الإنتاج' : 'Production',
      icon: Factory,
      items: [
        { path: '/production', icon: Factory, label: language === 'ar' ? 'الإنتاج' : 'Production' },
        { path: '/cost-control', icon: BarChart3, label: language === 'ar' ? 'ضبط التكاليف' : 'Contrôle des coûts' },
      ]
    },
    {
      id: 'restaurant',
      featureKey: 'restaurant',
      title: language === 'ar' ? 'المطعم' : 'Restaurant',
      icon: ChefHat,
      items: [
        { path: '/kitchen', icon: UtensilsCrossed, label: language === 'ar' ? 'شاشة المطبخ' : 'Cuisine' },
        { path: '/tables', icon: UtensilsCrossed, label: language === 'ar' ? 'خريطة الطاولات' : 'Tables' },
        { path: '/waiter', icon: ChefHat, label: language === 'ar' ? 'واجهة النادل' : 'Serveur' },
        { path: '/neighbors', icon: Store, label: language === 'ar' ? 'الجيران B2B' : 'Voisins B2B' },  // p335
        { path: '/restaurant-pos', icon: UtensilsCrossed, label: language === 'ar' ? 'POS المطعم' : 'POS Resto' },  // p339
        { path: '/delivery', icon: Bike, label: language === 'ar' ? 'طلبات التوصيل' : 'Livraisons' },
      ]  // p329: شاشات العرض انتقلت للإعدادات — صارت لكل الأنشطة
    },
    {
      id: 'bookings',
      featureKey: null,
      title: language === 'ar' ? 'الحجوزات' : 'Réservations',
      icon: CalendarCheck,
      items: [
        { path: '/bookings', icon: CalendarCheck, label: language === 'ar' ? 'الحجوزات العامة' : 'Réservations' },  // M7
      ]
    },
    {
      id: 'expenses',
      featureKey: 'expenses',
      title: language === 'ar' ? 'المصاريف' : 'Dépenses',
      icon: Receipt,
      items: [
        { path: '/expenses', icon: Receipt, label: language === 'ar' ? 'المصاريف' : 'Dépenses' },
      ]
    },
    {
      id: 'finance',
      featureKey: null,
      title: language === 'ar' ? 'المالية' : 'Finance',
      icon: Wallet,
      items: [
        { path: '/cash', icon: Wallet, label: t.cashManagement },
        { path: '/partners', icon: Handshake, label: language === 'ar' ? 'الشركاء والأرباح' : 'Associés & bénéfices', featureKey: 'partners' },
        { path: '/accounting', icon: BookOpen, label: language === 'ar' ? 'ميزان المراجعة' : 'Balance de vérification', featureKey: 'accounting' },
        { path: '/debts', icon: Receipt, label: t.debts },
        { path: '/tax-reports', icon: FileText, label: language === 'ar' ? 'الضرائب' : 'Taxes' },
        { path: '/currencies', icon: Coins, label: language === 'ar' ? 'العملات' : 'Devises' },
        { path: '/banking', icon: Landmark, label: language === 'ar' ? 'البنك' : 'Banque' },
        { path: '/ai-chat', icon: Sparkles, label: language === 'ar' ? 'المحاسب الذكي' : 'Comptable IA', featureKey: 'ai_bots' },
        { path: '/ai-agents', icon: Zap, label: language === 'ar' ? 'الوكلاء الذكيين' : 'Agents IA', featureKey: 'ai_bots' },
        { path: '/robots', icon: Bot, label: language === 'ar' ? 'الروبوتات' : 'Robots', featureKey: 'ai_bots' },
      ]
    },
    {
      id: 'employees',
      featureKey: 'employees',
      title: language === 'ar' ? 'الموظفون' : 'Employés',
      icon: Users,
      items: [
        ...(isAdmin ? [
          { path: '/employees', icon: Users, label: language === 'ar' ? 'الموظفين' : 'Employés' },
          { path: '/payroll', icon: Wallet, label: language === 'ar' ? 'قسائم الرواتب' : 'Fiches de paie' },  // M6
          { path: '/employee-activity', icon: Activity, label: language === 'ar' ? 'سجل النشاط' : 'Activité' },
          { path: '/employee-alerts', icon: Bell, label: language === 'ar' ? 'تنبيهات الحدود' : 'Alertes' },
          { path: '/task-management', icon: CheckSquare, label: language === 'ar' ? 'المهام' : 'Tâches' },
        ] : [])
      ]
    },
    {
      id: 'system-users',
      featureKey: null,
      title: language === 'ar' ? 'مستخدمي النظام' : 'Utilisateurs système',
      icon: Shield,
      items: [
        ...(isAdmin ? [
          { path: '/users', icon: Shield, label: language === 'ar' ? 'المستخدمين' : 'Utilisateurs' },
          { path: '/permissions', icon: Shield, label: language === 'ar' ? 'الصلاحيات' : 'Permissions' },
          { path: '/settings/sales-permissions', icon: Shield, label: language === 'ar' ? 'صلاحيات المبيعات' : 'Perm. ventes' },
        ] : [])
      ]
    },
    {
      id: 'services',
      featureKey: 'recharge',
      title: language === 'ar' ? 'خدمة شحن رصيد الجوال' : 'Recharge mobile',
      icon: Smartphone,
      items: [
        { path: '/services', icon: Store, label: language === 'ar' ? 'الخدمات' : 'Services' },
        { path: '/services/flexy', icon: Smartphone, label: language === 'ar' ? 'فليكسي' : 'Flexy' },
        { path: '/services/idoom', icon: Zap, label: language === 'ar' ? 'أيدوم' : 'Idoom' },
        { path: '/services/cards', icon: CreditCard, label: language === 'ar' ? 'بطاقات' : 'Cartes' },
        { path: '/services/operations', icon: Clock, label: language === 'ar' ? 'العمليات' : 'Opérations' },
        { path: '/services/profits', icon: DollarSign, label: language === 'ar' ? 'الأرباح' : 'Profits' },
        { path: '/services/transfers', icon: Receipt, label: language === 'ar' ? 'التحويلات' : 'Transferts' },
        { path: '/services/directory', icon: Users, label: language === 'ar' ? 'الدليل' : 'Annuaire' },
        { path: '/recharge', icon: Smartphone, label: t.recharge },
        { path: '/wallet-management', icon: Wallet, label: language === 'ar' ? 'المحفظة' : 'Portefeuille', featureKey: 'wallet' },
        ...(isAdmin ? [
          { path: '/margin-rules', icon: Percent, label: language === 'ar' ? 'هوامش الأسعار' : 'Marges' },  // p223
          { path: '/sim-management', icon: Zap, label: language === 'ar' ? 'إدارة الشرائح' : 'Gestion SIM' },
          { path: '/telecom-stock', icon: Package, label: language === 'ar' ? 'مخزون الشحن' : 'Stock recharge' },
        ] : [])
      ]
    },
    {
      id: 'digital-panel',
      featureKey: 'iptv',
      title: language === 'ar' ? 'الخدمات الرقمية (IPTV)' : 'Services digitaux (IPTV)',
      icon: Tv,
      items: [
        { path: '/digital-panel', icon: Tv, label: language === 'ar' ? 'لوحة البانل' : 'Tableau de bord' },
        { path: '/digital-panel/subscriptions', icon: Tv, label: language === 'ar' ? 'الاشتراكات' : 'Abonnements' },
        { path: '/digital-panel/resellers', icon: Users, label: language === 'ar' ? 'الموزّعون' : 'Revendeurs' },
        { path: '/digital-panel/services', icon: Boxes, label: language === 'ar' ? 'كتالوج الخدمات' : 'Catalogue' },
        ...(isAdmin ? [
          { path: '/digital-services', icon: Boxes, label: language === 'ar' ? 'إدارة الخدمات' : 'Gestion services', featureKey: 'digital_services' },
          { path: '/digital-admin', icon: Shield, label: language === 'ar' ? 'إدارة البانل' : 'Admin panel' },
        ] : [])
      ]
    },
    {
      id: 'repairs',
      featureKey: 'maintenance',
      title: language === 'ar' ? 'الصيانة' : 'Réparations',
      icon: Wrench,
      items: [
        { path: '/repairs', icon: Wrench, label: language === 'ar' ? 'الصيانة' : 'Réparations', subFeature: 'repair_tickets' },
        { path: '/repairs/new', icon: Smartphone, label: language === 'ar' ? 'استقبال جهاز' : 'Réception' },
        { path: '/repairs/parts', icon: Package, label: language === 'ar' ? 'قطع الغيار' : 'Pièces' },
        { path: '/defective-goods', icon: PackageX, label: language === 'ar' ? 'بضائع معيبة' : 'Défectueux' },
      ]
    },
    {
      id: 'ecommerce',
      featureKey: null,
      title: language === 'ar' ? 'التجارة الإلكترونية' : 'E-Commerce',
      icon: Store,
      items: [
        // ── p46: single entry — كل التجارة الإلكترونية داخل المركز ──
        { path: '/ecom-hub', icon: Inbox, label: language === 'ar' ? 'صندوق الطلبات الموحَّد' : 'Boîte unifiée', featureKey: 'ecommerce_hub' },
      ]
    },
    {
      id: 'settings',
      featureKey: null,
      title: language === 'ar' ? 'الإعدادات' : 'Paramètres',
      icon: Settings,
      items: [
        ...(isAdmin ? [
          { path: '/settings', icon: Settings, label: t.settings },
          { path: '/kyc', icon: ShieldCheck, label: language === 'ar' ? 'توثيق الهوية' : 'KYC' },  // M12
          { path: '/backup-system', icon: Database, label: language === 'ar' ? 'النسخ الاحتياطي' : 'Sauvegardes', featureKey: 'backup' },
          { path: '/data-import-export', icon: FileSpreadsheet, label: language === 'ar' ? 'استيراد/تصدير' : 'Import/Export' },
          { path: '/import-wizard', icon: Sparkles, label: language === 'ar' ? 'الاستيراد الذكي' : 'Import intelligent' },  // p151
          { path: '/legacy-migration', icon: Database, label: language === 'ar' ? 'الترحيل من نظام قديم' : 'Migration legacy' },  // p349
          { path: '/settings/sidebar', icon: LayoutDashboard, label: language === 'ar' ? 'ترتيب القائمة' : 'Ordre menu' },
          { path: '/settings/datetime', icon: Clock, label: language === 'ar' ? 'التاريخ والوقت' : 'Date & heure' },
          { path: '/settings/printing/template-editor', icon: FileText, label: language === 'ar' ? 'قوالب الطباعة' : 'Modèles impression' },
          { path: '/features', icon: Key, label: language === 'ar' ? 'إدارة الميزات' : 'Gestion fonctionnalités' },  // p270
          { path: '/integrations', icon: KeyRound, label: language === 'ar' ? 'مركز التكاملات' : 'Intégrations' },  // p287
          { path: '/screens', icon: Tv, label: language === 'ar' ? 'شاشات العرض' : 'Ecrans TV' },  // p329: لكل الأنشطة
          { path: '/screen-recording', icon: Cctv, label: language === 'ar' ? 'تسجيل الشاشة (DVR)' : 'Enregistrement écran', featureKey: 'screen_recording' },  // p281
        ] : []),
        ...(isEffectiveSuperAdmin ? [
          { path: '/motherboard', icon: CircuitBoard, label: language === 'ar' ? 'اللوحة الأم' : 'Carte mère', minRole: 'super_admin' },
        ] : [])
      ]
    },
    {
      id: 'messages-notifications',
      featureKey: null,
      title: language === 'ar' ? 'الرسائل والإشعارات' : 'Messages & Notifications',
      icon: Bell,
      items: [
        ...(isAdmin ? [
          { path: '/notifications', icon: Bell, label: language === 'ar' ? 'الإشعارات' : 'Notifications', subFeature: 'push_notifications' },
          { path: '/smart-notifications', icon: Bell, label: language === 'ar' ? 'إشعارات ذكية' : 'Notif. IA' },
          { path: '/email-notifications', icon: Mail, label: language === 'ar' ? 'إشعارات البريد' : 'Email', subFeature: 'email_notifications' },
          { path: '/internal-chat', icon: MessageCircle, label: language === 'ar' ? 'الدردشة' : 'Chat' },
          { path: '/whatsapp', icon: MessageSquare, label: 'WhatsApp', featureKey: 'whatsapp' },
          { path: '/support', icon: LifeBuoy, label: language === 'ar' ? 'تذاكر الدعم' : 'Support' },
        ] : [])
      ]
    }
  ];

  // p583: simplified sidebar for the restaurant/pizzeria sector — only what a
  // restaurant needs daily. Section ids intentionally match the defaults so a
  // saved custom sidebar order still maps cleanly (and cannot re-add removed
  // items: items resolve against THESE lists).
  const restoNavSections = [
    {
      id: 'home',
      featureKey: null,
      title: language === 'ar' ? 'الرئيسية' : 'Accueil',
      icon: LayoutDashboard,
      items: [
        { path: '/', icon: LayoutDashboard, label: t.dashboard },
      ]
    },
    {
      id: 'sales',
      featureKey: null,
      title: language === 'ar' ? 'نقطة البيع' : 'Caisse',
      icon: ShoppingCart,
      items: [
        { path: '/restaurant-pos', icon: UtensilsCrossed, label: language === 'ar' ? 'نقطة البيع' : 'Point de vente', featureKey: 'restaurant' },
        { path: '/tables', icon: UtensilsCrossed, label: language === 'ar' ? 'الطاولات' : 'Tables', featureKey: 'restaurant' },
        { path: '/kitchen', icon: ChefHat, label: language === 'ar' ? 'شاشة المطبخ' : 'Cuisine', featureKey: 'restaurant' },
        { path: '/waiter', icon: ChefHat, label: language === 'ar' ? 'واجهة النادل' : 'Serveur', featureKey: 'restaurant' },
        { path: '/delivery', icon: Bike, label: language === 'ar' ? 'طلبات التوصيل' : 'Livraisons', featureKey: 'restaurant' },
        { path: '/sales', icon: Receipt, label: language === 'ar' ? 'سجل المبيعات' : 'Ventes' },
      ]
    },
    {
      id: 'products',
      featureKey: 'inventory',
      title: language === 'ar' ? 'المنيو والمخزون' : 'Menu & Stock',
      icon: Package,
      items: [
        { path: '/products', icon: Package, label: language === 'ar' ? 'المنتجات والمنيو' : 'Produits & menu', subFeature: 'products' },
        { path: '/product-families', icon: FolderTree, label: t.productFamilies, subFeature: 'categories' },
        { path: '/inventory-count', icon: ClipboardList, label: language === 'ar' ? 'جرد المخزون' : 'Inventaire', subFeature: 'inventory_count' },
        { path: '/price-history', icon: History, label: language === 'ar' ? 'سجل الأسعار' : 'Historique prix' },
        { path: '/production', icon: ChefHat, label: language === 'ar' ? 'الوصفات والإنتاج' : 'Recettes & production', featureKey: 'production' },  // p603
        { path: '/cost-control', icon: BarChart3, label: language === 'ar' ? 'ضبط التكاليف' : 'Contrôle des coûts', featureKey: 'production' },
        { path: '/extras-manager', icon: UtensilsCrossed, label: language === 'ar' ? 'الإضافات والمحذوفات' : 'Suppléments & retraits' },  // p621
      ]
    },
    {
      id: 'purchases',
      featureKey: 'purchases',
      title: language === 'ar' ? 'المشتريات' : 'Achats',
      icon: ShoppingBag,
      items: [
        { path: '/purchases', icon: ShoppingBag, label: t.purchases, subFeature: 'purchase_orders' },
        { path: '/suppliers', icon: Truck, label: t.suppliers, subFeature: 'suppliers' },
      ]
    },
    {
      id: 'finance',
      featureKey: null,
      title: language === 'ar' ? 'المالية' : 'Finance',
      icon: Wallet,
      items: [
        { path: '/cash', icon: Wallet, label: t.cashManagement },
        { path: '/expenses', icon: Receipt, label: language === 'ar' ? 'المصاريف' : 'Dépenses', featureKey: 'expenses' },
        { path: '/workers', icon: Users, label: language === 'ar' ? 'العمال' : 'Employes', featureKey: 'restaurant' },
        { path: '/daily-report', icon: Calendar, label: language === 'ar' ? 'التقرير اليومي' : 'Rapport journalier' },
        { path: '/reports', icon: BarChart3, label: language === 'ar' ? 'التقارير' : 'Rapports', featureKey: 'reports' },
      ]
    },
    {
      id: 'settings',
      featureKey: null,
      title: language === 'ar' ? 'الإعدادات' : 'Paramètres',
      icon: Settings,
      items: [
        ...(isAdmin ? [
          { path: '/settings', icon: Settings, label: t.settings },
          { path: '/screens', icon: Tv, label: language === 'ar' ? 'شاشات العرض' : 'Ecrans TV' },
          { path: '/users', icon: Shield, label: language === 'ar' ? 'المستخدمين' : 'Utilisateurs' },
          { path: '/settings/sidebar', icon: LayoutDashboard, label: language === 'ar' ? 'ترتيب القائمة' : 'Ordre menu' },
        ] : [])
      ]
    },
  ];

  // Derive cashier-allowed paths from sidebarMenu.js (single source of truth via minRole)
  const CASHIER_ALLOWED_PATHS = new Set(
    defaultMenuSections.flatMap(section =>
      section.items
        .filter(item => item.minRole === 'cashier')
        .map(item => item.path)
    )
  );
  // p583: restaurant-sector cashiers work on the restaurant POS screens
  if (isRestoSector) {
    ['/restaurant-pos', '/tables', '/kitchen', '/waiter', '/delivery'].forEach(p => CASHIER_ALLOWED_PATHS.add(p));
  }

  // Filter sections based on feature flags.
  // Supports three levels of filtering:
  //   1. Section-level featureKey  — hides the entire section
  //   2. item.subFeature           — hides items within a feature category (nested format)
  //   3. item.featureKey           — hides individual items using a flat flag
  //   4. item.minRole              — hides items that require a higher role than current user
  const filterNavSections = (sections) => {
    return sections
      .filter(section => {
        if (!section.featureKey) return true;
        return isFeatureEnabled(section.featureKey);
      })
      .map(section => {
        const filteredItems = section.items.filter(item => {
          // minRole guard: hide super-admin-only items from tenants/agents/cashiers
          // (allow when super-admin is impersonating a tenant)
          if (item.minRole === 'super_admin' && !isEffectiveSuperAdmin) return false;
          // Section-scoped sub-feature check (plan-level nested format)
          if (section.featureKey && item.subFeature) {
            if (!isFeatureEnabled(section.featureKey, item.subFeature)) return false;
          }
          // Item-level flat feature key (per-tenant override format)
          if (item.featureKey) {
            if (!isFeatureEnabled(item.featureKey)) return false;
          }
          return true;
        });
        return { ...section, items: filteredItems };
      })
      .filter(section => section.items.length > 0);
  };

  // Cashier role sees only the allowed subset of nav items
  const filterNavSectionsForCashier = (sections) => {
    return sections
      .map(section => ({
        ...section,
        items: section.items.filter(item => CASHIER_ALLOWED_PATHS.has(item.path)),
      }))
      .filter(section => section.items.length > 0);
  };

  // Select navigation based on user type
  // p583: restaurant/pizzeria tenants get the simplified section set
  const tenantBaseSections = isRestoSector ? restoNavSections : tenantNavSections;
  const defaultNavSections = isSuperAdmin
    ? superAdminNavSections
    : isCashier
      ? filterNavSectionsForCashier(tenantBaseSections)
      : filterNavSections(tenantBaseSections);

  // Build navSections from customSidebarOrder if available
  const navSections = (() => {
    const dedupeSections = (sections) => sections.map(section => ({
      ...section,
      items: Array.from(new Map(section.items.map(i => [i.path, i])).values()),
    }));
    if (!customSidebarOrder) return dedupeSections(defaultNavSections);
    
    // Create a map of default sections for quick lookup
    const defaultMap = {};
    defaultNavSections.forEach(section => {
      defaultMap[section.id] = section;
    });
    
    // Build sections based on custom order
    const built = customSidebarOrder
      .filter(customSection => customSection.visible !== false)
      .map(customSection => {
        const defaultSection = defaultMap[customSection.id];
        if (defaultSection) {
          // Use default section but apply custom item order and visibility
          const customItemPaths = [...new Set(
            customSection.items
              .filter(item => item.visible !== false)
              .map(item => item.path)
          )];
          
          const orderedItems = customItemPaths
            .map(path => defaultSection.items.find(item => item.path === path))
            .filter(Boolean);
          
          return {
            ...defaultSection,
            title: language === 'ar' ? customSection.titleAr : customSection.titleFr,
            icon: iconMap[customSection.icon] || defaultSection.icon,
            items: orderedItems.length > 0 ? orderedItems : defaultSection.items
          };
        }
        
        // Built-in section that is absent from defaults (filtered out by feature flag
        // or admin gating). Do NOT render it from saved custom data — that would bypass
        // isAdmin/feature filtering and expose admin-only sections to non-admins. Skip it.
        if (!customSection.isCustom) {
          return null;
        }

        // Truly user-created custom section - convert from saved format
        return {
          id: customSection.id,
          title: language === 'ar' ? customSection.titleAr : customSection.titleFr,
          icon: iconMap[customSection.icon] || Package,
          items: customSection.items
            .filter(item => item.visible !== false)
            .map(item => ({
              path: item.path,
              icon: iconMap[item.icon] || Package,
              label: language === 'ar' ? item.labelAr : item.labelFr
            }))
        };
      })
      .filter(Boolean)
      .filter(section => section.items.length > 0);

    // Final dedupe pass: ensure each section.items has unique paths. This
    // silences the React duplicate-key warning when sections are merged from
    // multiple sources (defaults + custom order + built-in items).
    const dedupedBuilt = dedupeSections(built);
    if (dedupedBuilt.length === 0) {
      const hasResolvableSavedSection = customSidebarOrder.some(
        customSection => defaultMap[customSection.id] || customSection.isCustom === true
      );
      if (!hasResolvableSavedSection) {
        return dedupeSections(defaultNavSections);
      }
    }
    return dedupedBuilt;
  })();

  // Auto-expand section containing active page
  useEffect(() => {
    const currentPath = location.pathname;
    const activeSection = navSections.find(section => 
      section.items?.some(item => {
        if (item.path === '/') return currentPath === '/';
        return currentPath.startsWith(item.path);
      })
    );
    if (activeSection && !expandedSections.includes(activeSection.title)) {
      setExpandedSections(prev => [...prev, activeSection.title]);
    }
  }, [location.pathname]); // eslint-disable-line react-hooks/exhaustive-deps

  // Preserve sidebar scroll position across navigation (Layout remounts per page)
  useEffect(() => {
    const saved = sessionStorage.getItem('sidebarScroll');
    if (saved && navRef.current) {
      requestAnimationFrame(() => {
        if (navRef.current) navRef.current.scrollTop = parseInt(saved, 10);
      });
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const isActive = (path) => {
    if (path === '/') return location.pathname === '/';
    return location.pathname.startsWith(path);
  };

  // p597: الطباخ يرى شاشة المطبخ فقط — بلا قائمة جانبية ولا ترويسة ولا شريط سفلي
  if (isCook) {
    return (
      <div className="min-h-screen bg-background">
        <button onClick={logout} title={language === 'ar' ? 'خروج' : 'Sortir'} data-testid="cook-logout"
          className="fixed top-2 left-2 z-50 p-2 rounded-lg bg-black/40 text-white hover:bg-black/60">
          <LogOut className="h-4 w-4" />
        </button>
        <main>{children}</main>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background">
      {/* Mobile Header */}
      <header className="md:hidden fixed top-0 inset-x-0 z-50 bg-card/80 backdrop-blur-md border-b">
        <div className="flex items-center justify-between px-4 h-16">
          <div className="flex items-center">
            {/* p214: back button — hidden on the dashboard */}
            {location.pathname !== '/' && (
              <button
                onClick={() => navigate(-1)}
                className="p-2 hover:bg-muted rounded-lg"
                data-testid="nav-back-btn"
                title={language === 'ar' ? 'رجوع' : 'Retour'}
              >
                {isRTL ? <ArrowRight className="h-5 w-5" /> : <ArrowLeft className="h-5 w-5" />}
              </button>
            )}
            <button
            onClick={() => setSidebarOpen(true)}
            className="p-2 hover:bg-muted rounded-lg"
            data-testid="mobile-menu-btn"
          >
            <Menu className="h-6 w-6" />
            </button>
          </div>

          <div className="flex items-center gap-2 min-w-0">
            {brandLogo ? (
              <img src={brandLogo} alt={brandName} className="h-8 w-8 rounded-lg object-cover border flex-shrink-0" />
            ) : (
              <Shield className="h-6 w-6 text-primary flex-shrink-0" />
            )}
            <h1 className="font-bold text-lg truncate">{brandName}</h1>
          </div>
          
          <div className="flex items-center gap-1">
            {/* p167: quick icons — unified orders inbox + notifications (mobile header) */}
            <button
              onClick={() => navigate('/ecom-hub')}
              className="relative p-2 hover:bg-muted rounded-lg"
              data-testid="mobile-orders-shortcut-btn"
              title={language === 'ar' ? 'صندوق الطلبات الموحَّد' : 'Boîte de commandes unifiée'}
            >
              <ShoppingBag className="h-5 w-5" />
              {pendingStoreOrders > 0 && (
                <span className="absolute -top-0.5 -right-0.5 h-4 w-4 rounded-full bg-red-500 text-white text-[10px] flex items-center justify-center font-bold" data-testid="mobile-orders-shortcut-badge">
                  {pendingStoreOrders}
                </span>
              )}
            </button>
            <button
              onClick={() => navigate(posPath)}
              className="p-2 hover:bg-muted rounded-lg"
              data-testid="mobile-header-pos-btn"
              title={language === 'ar' ? 'نقطة البيع' : 'Point de vente'}
            >
              <ShoppingCart className="h-5 w-5" />
            </button>
            <NotificationBell />
            <button
              onClick={toggleTheme}
              className="p-2 hover:bg-muted rounded-lg"
              data-testid="mobile-theme-toggle"
            >
              {isDark ? <Sun className="h-5 w-5" /> : <Moon className="h-5 w-5" />}
            </button>
            <button
              onClick={toggleLanguage}
              className="p-2 hover:bg-muted rounded-lg"
              data-testid="mobile-lang-toggle"
            >
              <Globe className="h-5 w-5" />
            </button>
          </div>
        </div>
      </header>

      {/* Mobile Sidebar Overlay */}
      {sidebarOpen && (
        <div 
          className="md:hidden fixed inset-0 bg-black/50 z-50"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      {/* Sidebar */}
      <aside 
        className={`
          fixed top-0 ${isRTL ? 'right-0' : 'left-0'} z-50 h-full bg-card border-e
          transform transition-all duration-300 ease-in-out
          ${collapsed ? 'w-16' : 'w-64'}
          ${sidebarOpen ? 'translate-x-0' : isRTL ? 'translate-x-full' : '-translate-x-full'}
          md:translate-x-0
        `}
      >
        <div className="flex flex-col h-full">
          {/* Logo + Tenant identity */}
          <div className={`flex items-center justify-between h-16 border-b ${collapsed ? 'px-2' : 'px-4'}`}>
            <div className="flex items-center gap-2 min-w-0">
              {brandLogo ? (
                <img src={brandLogo} alt={brandName} className="h-9 w-9 rounded-lg object-cover flex-shrink-0 border" />
              ) : (
                <Shield className="h-7 w-7 text-primary flex-shrink-0" />
              )}
              {!collapsed && (
                <div className="min-w-0">
                  <span className="font-bold text-base block truncate leading-tight">{brandName}</span>
                  {user?.name && (
                    <span className="text-xs text-muted-foreground block truncate leading-tight">{user.name}</span>
                  )}
                </div>
              )}
            </div>
            <button
              onClick={() => setSidebarOpen(false)}
              className="md:hidden p-1 hover:bg-muted rounded flex-shrink-0"
            >
              <X className="h-5 w-5" />
            </button>
          </div>

          {/* Tenant user email (moved to top) */}
          {!collapsed && user?.email && (
            <div className="px-4 py-1.5 border-b flex items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground truncate">{user.email}</span>
              {isAdmin && (
                <span className="flex-shrink-0 px-2 py-0.5 text-[10px] bg-primary/10 text-primary rounded-full">Admin</span>
              )}
            </div>
          )}

          {/* Compact control toolbar — medium icons to save space for section titles */}
          {!reorderMode && (
            <div className={`hidden md:flex items-center border-b py-1.5 ${collapsed ? 'flex-col gap-1 px-1' : 'justify-center gap-1 px-2'}`}>
              {/* Collapse / expand the whole sidebar */}
              <button
                onClick={() => setSidebarCollapsed(!sidebarCollapsed)}
                className="p-2 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
                title={collapsed ? t.expandSidebar : t.collapseSidebar}
                data-testid="sidebar-toggle-btn"
              >
                {collapsed ? (
                  isRTL ? <ChevronLeft className="h-5 w-5" /> : <ChevronRight className="h-5 w-5" />
                ) : (
                  isRTL ? <ChevronRight className="h-5 w-5" /> : <ChevronLeft className="h-5 w-5" />
                )}
              </button>

              {!collapsed && (
                <>
                  {/* Expand all sections */}
                  <button
                    onClick={() => setExpandedSections(navSections.map(s => s.title))}
                    className="p-2 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
                    title={language === 'ar' ? 'فتح الكل' : 'Tout ouvrir'}
                    data-testid="expand-all-btn"
                  >
                    <ChevronsDown className="h-5 w-5" />
                  </button>
                  {/* Collapse all sections */}
                  <button
                    onClick={() => setExpandedSections([])}
                    className="p-2 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
                    title={language === 'ar' ? 'غلق الكل' : 'Tout fermer'}
                    data-testid="collapse-all-btn"
                  >
                    <ChevronsUp className="h-5 w-5" />
                  </button>
                  {/* Drag-reorder menu (tenant admin only) */}
                  {isAdmin && !isSuperAdmin && (
                    <button
                      onClick={() => setReorderMode(true)}
                      className="p-2 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
                      title={language === 'ar' ? 'ترتيب القائمة بالسحب' : 'Réorganiser le menu'}
                      data-testid="sidebar-reorder-btn"
                    >
                      <GripVertical className="h-5 w-5" />
                    </button>
                  )}
                </>
              )}
            </div>
          )}

          {/* Inline reorder mode */}
          {reorderMode && !collapsed && (
            <div className="flex-1 overflow-hidden">
              <SidebarReorder
                navSections={navSections}
                language={language}
                onClose={() => setReorderMode(false)}
              />
            </div>
          )}

          {/* Navigation */}
          {!(reorderMode && !collapsed) && (
          <nav
            ref={navRef}
            onScroll={(e) => sessionStorage.setItem('sidebarScroll', String(e.currentTarget.scrollTop))}
            className="flex-1 p-2 space-y-1 overflow-y-auto"
          >
            {navSections.map((section) => (
              <div key={section.title} className="mb-2">
                {/* Section Header */}
                {!collapsed && (
                  <button
                    onClick={() => toggleSection(section.title)}
                    className="w-full flex items-center justify-between px-3 py-2 text-sm font-bold text-foreground uppercase tracking-wider hover:bg-muted/50 rounded-lg transition-colors"
                  >
                    <div className="flex items-center gap-2">
                      <section.icon className="h-4 w-4" />
                      <span>{section.title}</span>
                    </div>
                    <ChevronDown className={`h-4 w-4 transition-transform ${expandedSections.includes(section.title) ? 'rotate-180' : ''}`} />
                  </button>
                )}
                
                {/* Section Items */}
                {(collapsed || expandedSections.includes(section.title)) && (
                  <div className={`space-y-1 ${!collapsed ? 'mt-1 ms-2' : ''}`}>
                    {Array.from(new Map(section.items.map(i => [i.path, i])).values()).map((item) => (
                      <Link
                        key={`${section.id || section.title}-${item.path}`}
                        to={item.path}
                        onClick={() => setSidebarOpen(false)}
                        className={`flex items-center gap-3 px-3 py-2 rounded-lg transition-all duration-200 ${
                          isActive(item.path) 
                            ? 'bg-primary text-primary-foreground font-medium shadow-md ring-2 ring-primary/30' 
                            : 'hover:bg-muted text-muted-foreground hover:text-foreground'
                        } ${collapsed ? 'justify-center' : ''}`}
                        data-testid={`nav-${item.path.replace(/\//g, '-') || 'home'}`}
                        title={collapsed ? item.label : ''}
                      >
                        <item.icon className={`h-5 w-5 flex-shrink-0 ${isActive(item.path) ? '' : 'opacity-70'}`} />
                        {!collapsed && <span className="truncate text-sm">{item.label}</span>}
                        {!collapsed && item.path === '/products' && lowStockCount > 0 && (
                          <span className="ms-auto shrink-0 h-4 min-w-4 px-1 text-[10px] font-bold bg-red-500 text-white rounded-full flex items-center justify-center">
                            {lowStockCount > 99 ? '99+' : lowStockCount}
                          </span>
                        )}
                        {collapsed && item.path === '/products' && lowStockCount > 0 && (
                          <span className="absolute top-0.5 end-0.5 h-3 w-3 bg-red-500 rounded-full border border-card" />
                        )}
                      </Link>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </nav>
          )}

          {/* Logout */}
          <div className={`p-2 border-t ${collapsed ? 'px-2' : 'p-4'}`}>
            <Button
              variant="outline"
              className={`w-full gap-2 ${collapsed ? 'justify-center px-2' : 'justify-start'}`}
              onClick={handleLogout}
              data-testid="logout-btn"
              title={collapsed ? t.logout : ''}
            >
              <LogOut className="h-4 w-4 flex-shrink-0" />
              {!collapsed && t.logout}
            </Button>
          </div>
        </div>
      </aside>

      {/* Main Content */}
      <div className={`transition-all duration-300 ${collapsed ? 'md:ms-16' : 'md:ms-64'}`}>
        {/* Desktop Header */}
        <header className="hidden md:flex items-center justify-between h-16 px-8 bg-card/80 backdrop-blur-md border-b sticky top-0 z-40">
          {/* p214: back button — hidden on the dashboard */}
          {location.pathname !== '/' && (
            <button
              onClick={() => navigate(-1)}
              className="p-2 me-2 rounded-lg hover:bg-muted transition-colors"
              data-testid="nav-back-btn"
              title={language === 'ar' ? 'رجوع' : 'Retour'}
            >
              {isRTL ? <ArrowRight className="h-5 w-5 text-muted-foreground" /> : <ArrowLeft className="h-5 w-5 text-muted-foreground" />}
            </button>
          )}
          {/* Search Bar - Using UnifiedSearch */}
          <div className="flex-1 max-w-xl">
            <UnifiedSearch mode="header" />
          </div>

          <div className="flex items-center gap-4 ms-6">
            {/* Orders shortcut — صندوق الطلبات الموحَّد */}
            <button
              onClick={() => navigate('/ecom-hub')}
              className="relative p-2 rounded-lg hover:bg-muted transition-colors"
              data-testid="orders-shortcut-btn"
              title={language === 'ar' ? 'صندوق الطلبات الموحَّد' : 'Boîte de commandes unifiée'}
            >
              <ShoppingBag className="h-5 w-5 text-muted-foreground" />
              {pendingStoreOrders > 0 && (
                <span className="absolute -top-0.5 -right-0.5 h-5 w-5 rounded-full bg-red-500 text-white text-xs flex items-center justify-center font-bold animate-pulse" data-testid="orders-shortcut-badge">
                  {pendingStoreOrders}
                </span>
              )}
            </button>

            {/* Notifications */}
            <NotificationBell />

            {/* p175: POS quick icon — نقطة البيع بجانب مبدّل اللغة */}
            <button
              onClick={() => navigate(posPath)}
              className="p-2 rounded-lg hover:bg-muted transition-colors"
              data-testid="header-pos-btn"
              title={language === 'ar' ? 'نقطة البيع' : 'Point de vente'}
            >
              <ShoppingCart className="h-5 w-5 text-muted-foreground" />
            </button>

            {/* Language Toggle */}
            <div className="flex items-center gap-2">
              <button
                onClick={() => toggleLanguage()}
                className={`lang-btn ${language === 'fr' ? 'active' : ''}`}
                data-testid="lang-fr-btn"
              >
                FR
              </button>
              <button
                onClick={() => toggleLanguage()}
                className={`lang-btn ${language === 'ar' ? 'active' : ''}`}
                data-testid="lang-ar-btn"
              >
                عربي
              </button>
            </div>

            {/* Theme Toggle */}
            <button
              onClick={toggleTheme}
              className="p-2 hover:bg-muted rounded-lg transition-colors"
              data-testid="theme-toggle-btn"
              title={isDark ? (language === 'ar' ? 'الوضع الفاتح' : 'Mode clair') : (language === 'ar' ? 'الوضع المظلم' : 'Mode sombre')}
            >
              {isDark ? (
                <Sun className="h-5 w-5 text-amber-500" />
              ) : (
                <Moon className="h-5 w-5 text-slate-600" />
              )}
            </button>

            {/* Install App Button */}
            <button
              onClick={handleInstallClick}
              className="p-2 hover:bg-muted rounded-lg transition-colors flex items-center gap-2 bg-primary/10 text-primary"
              data-testid="install-app-btn"
              title={language === 'ar' ? 'تثبيت التطبيق' : 'Installer l\'app'}
            >
              <Download className="h-5 w-5" />
              <span className="hidden lg:inline text-sm font-medium">
                {language === 'ar' ? 'تثبيت' : 'Installer'}
              </span>
            </button>

            {/* p628: تحميل برنامج الطابعة (وكيل المطبخ) */}
            <button
              onClick={handleAgentDownload}
              className="p-2 hover:bg-muted rounded-lg transition-colors text-emerald-600"
              data-testid="agent-download-btn"
              title={language === 'ar' ? 'تحميل برنامج الطابعة' : 'Telecharger l\'agent imprimante'}
            >
              <Printer className="h-5 w-5" />
            </button>
          </div>
        </header>

        {/* Page Content */}
        <main className="p-6 md:p-8 pt-20 md:pt-8 pb-24 md:pb-8">
          {isImpersonating && (
            <div data-testid="impersonation-banner" className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-300 bg-amber-50 px-4 py-2 text-sm dark:border-amber-700/50 dark:bg-amber-900/20">
              <div className="text-amber-800 dark:text-amber-200">
                {language === 'ar' ? `🔁 أنت تتصفح كحساب: ${user?.name || user?.email || ''}` : `🔁 Vous naviguez en tant que: ${user?.name || user?.email || ''}`}
              </div>
              <button
                type="button"
                data-testid="stop-impersonation-btn"
                onClick={stopImpersonation}
                className="rounded-md bg-amber-600 px-3 py-1 text-white hover:bg-amber-700"
              >
                {language === 'ar' ? 'العودة لحساب السوبر-أدمن' : 'Retour au super-admin'}
              </button>
            </div>
          )}
          {showSubBanner && (
            <div data-testid="subscription-banner" className={`mb-4 flex flex-wrap items-center gap-3 rounded-lg border px-4 py-2 text-sm ${subExpired ? 'border-red-300 bg-red-50 dark:border-red-700/50 dark:bg-red-900/20' : 'border-amber-300 bg-amber-50 dark:border-amber-700/50 dark:bg-amber-900/20'}`}>
              <div className={subExpired ? 'text-red-800 dark:text-red-200' : 'text-amber-800 dark:text-amber-200'}>
                {subExpired
                  ? (language === 'ar'
                      ? (user?.is_trial ? 'انتهت الفترة التجريبية — فعّل اشتراكك لمواصلة استخدام المنصة' : 'انتهى اشتراكك — جدّد الآن لمواصلة استخدام المنصة')
                      : (user?.is_trial ? 'Votre essai a expire — activez un abonnement pour continuer' : 'Votre abonnement a expire — renouvelez-le pour continuer'))
                  : (language === 'ar'
                      ? `⏳ تبقّى ${subDaysLeft} ${subDaysLeft === 1 ? 'يوم' : 'أيام'} على ${user?.is_trial ? 'نهاية الفترة التجريبية' : 'انتهاء اشتراكك'}`
                      : `⏳ ${subDaysLeft} jour(s) restant(s) ${user?.is_trial ? "avant la fin de l'essai" : "avant l'expiration de votre abonnement"}`)}
              </div>
            </div>
          )}
          {children}
        </main>
      </div>

      {/* p276: mobile bottom navigation */}
      <MobileBottomBar language={language} isCashier={isCashier} posPath={posPath} onMore={() => setSidebarOpen(true)} />

      {/* Global Search Modal (Ctrl+K) */}
      <GlobalSearchModal
        open={showGlobalSearch}
        onClose={() => setShowGlobalSearch(false)}
        language={language}
      />
    </div>
  );
};
