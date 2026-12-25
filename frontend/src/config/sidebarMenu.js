// Canonical sidebar menu definition — SINGLE SOURCE OF TRUTH.
// MUST mirror tenantNavSections in components/Layout.js (matched by section `id`
// and item `path`). Consumed by both the reorder editor page (SidebarSettingsPage)
// and the inline sidebar reorder (SidebarReorder). When the real sidebar changes,
// update this list to match.
export const defaultMenuSections = [
  {
    id: 'home',
    titleAr: 'الرئيسية',
    titleFr: 'Accueil',
    icon: 'LayoutDashboard',
    visible: true,
    isCustom: false,
    items: [
      { id: 'dashboard', path: '/', icon: 'LayoutDashboard', labelAr: 'لوحة التحكم', labelFr: 'Tableau de bord', visible: true },
      { id: 'manager', path: '/manager', icon: 'Smartphone', labelAr: 'لوحة المدير', labelFr: 'Tableau manager', visible: true },
    ]
  },
  {
    id: 'real-estate-crm',
    titleAr: 'إدارة العملاء العقارية',
    titleFr: 'CRM immobilier',
    icon: 'Building2',
    visible: true,
    isCustom: false,
    items: [
      { id: 'crm', path: '/crm', icon: 'Building2', labelAr: 'إدارة العملاء العقارية', labelFr: 'CRM immobilier', visible: true },
    ]
  },
  {
    id: 'customers',
    titleAr: 'الزبائن',
    titleFr: 'Clients',
    icon: 'Users',
    visible: true,
    isCustom: false,
    items: [
      { id: 'customers', path: '/customers', icon: 'Users', labelAr: 'الزبائن', labelFr: 'Clients', visible: true, minRole: 'cashier' },
      { id: 'customer-families', path: '/customer-families', icon: 'FolderTree', labelAr: 'عائلات الزبائن', labelFr: 'Familles clients', visible: true, minRole: 'admin' },
      { id: 'customer-debts', path: '/customer-debts', icon: 'CreditCard', labelAr: 'ديون الزبائن', labelFr: 'Dettes clients', visible: true },
      { id: 'loyalty', path: '/loyalty', icon: 'Award', labelAr: 'الولاء', labelFr: 'Fidélité', visible: true, minRole: 'admin' },
      { id: 'ecom-hub-store-loyalty', path: '/ecom-hub/store/loyalty', icon: 'Award', labelAr: 'الولاء', labelFr: 'Fidélité', visible: true },  // p270 sync
    ]
  },
  {
    id: 'products',
    titleAr: 'المنتجات',
    titleFr: 'Produits',
    icon: 'Package',
    visible: true,
    isCustom: false,
    items: [
      { id: 'products', path: '/products', icon: 'Package', labelAr: 'المنتجات', labelFr: 'Produits', visible: true, minRole: 'cashier' },
      { id: 'product-families', path: '/product-families', icon: 'FolderTree', labelAr: 'عائلات المنتجات', labelFr: 'Familles produits', visible: true, minRole: 'admin' },
      { id: 'warehouses', path: '/warehouses', icon: 'Warehouse', labelAr: 'المخازن', labelFr: 'Entrepôts', visible: true, minRole: 'admin' },
      { id: 'inventory-count', path: '/inventory-count', icon: 'ClipboardList', labelAr: 'جرد المخزون', labelFr: 'Inventaire', visible: true, minRole: 'admin' },
      { id: 'barcode-print', path: '/barcode-print', icon: 'QrCode', labelAr: 'الباركود', labelFr: 'Codes-barres', visible: true, minRole: 'admin' },
      { id: 'bulk-price-update', path: '/bulk-price-update', icon: 'DollarSign', labelAr: 'تحديث الأسعار الجماعي', labelFr: 'Mise à jour prix en masse', visible: true, minRole: 'admin' },
      { id: 'price-history', path: '/price-history', icon: 'Clock', labelAr: 'سجل الأسعار', labelFr: 'Historique prix', visible: true },
      { id: 'products-defective-goods', path: '/defective-goods', icon: 'Package', labelAr: 'بضائع معيبة', labelFr: 'Défectueux', visible: true },
      { id: 'expiry-report', path: '/expiry-report', icon: 'CalendarClock', labelAr: 'انتهاء الصلاحية', labelFr: 'Expirations', visible: true },  // p270 sync
      { id: 'extras-manager', path: '/extras-manager', icon: 'UtensilsCrossed', labelAr: 'الإضافات والمحذوفات', labelFr: 'Suppléments & retraits', visible: true },
    ]
  },
  {
    id: 'purchases',
    titleAr: 'المشتريات',
    titleFr: 'Achats',
    icon: 'ShoppingBag',
    visible: true,
    isCustom: false,
    items: [
      { id: 'purchases', path: '/purchases', icon: 'ShoppingBag', labelAr: 'المشتريات', labelFr: 'Achats', visible: true, minRole: 'admin' },
      { id: 'suppliers', path: '/suppliers', icon: 'Truck', labelAr: 'الموردين', labelFr: 'Fournisseurs', visible: true, minRole: 'admin' },
      { id: 'supplier-families', path: '/supplier-families', icon: 'FolderTree', labelAr: 'عائلات الموردين', labelFr: 'Familles fournisseurs', visible: true, minRole: 'admin' },
      { id: 'supplier-tracking', path: '/supplier-tracking', icon: 'Truck', labelAr: 'تتبع الموردين', labelFr: 'Suivi fournisseurs', visible: true },
      { id: 'auto-reorder', path: '/auto-reorder', icon: 'PackagePlus', labelAr: 'إعادة الطلب التلقائي', labelFr: 'Réapprovisionnement auto', visible: true },
    ]
  },
  {
    id: 'sales',
    titleAr: 'المبيعات',
    titleFr: 'Ventes',
    icon: 'ShoppingCart',
    visible: true,
    isCustom: false,
    items: [
      { id: 'pos', path: '/pos', icon: 'ShoppingCart', labelAr: 'نقطة البيع', labelFr: 'Point de vente', visible: true, minRole: 'cashier' },
      { id: 'sales', path: '/sales', icon: 'Receipt', labelAr: 'المبيعات', labelFr: 'Ventes', visible: true },
      { id: 'quotations', path: '/quotations', icon: 'FileText', labelAr: 'عروض الأسعار', labelFr: 'Devis', visible: true },
      { id: 'gift-cards', path: '/gift-cards', icon: 'Gift', labelAr: 'بطاقات الهدايا', labelFr: 'Cartes cadeaux', visible: true },
      { id: 'fixed-assets', path: '/fixed-assets', icon: 'Building2', labelAr: 'الأصول الثابتة', labelFr: 'Immobilisations', visible: true },
      { id: 'cod-settlements', path: '/cod-settlements', icon: 'HandCoins', labelAr: 'مصالحة COD', labelFr: 'Règlements COD', visible: true },
      { id: 'van-sales', path: '/van-sales', icon: 'Truck', labelAr: 'البيع المتجول', labelFr: 'Vente ambulante', visible: true },
      { id: 'daily-sessions', path: '/daily-sessions', icon: 'Clock', labelAr: 'حصص البيع', labelFr: 'Sessions', visible: true, minRole: 'admin' },
      { id: 'sales-advanced-report', path: '/sales/advanced-report', icon: 'BarChart3', labelAr: 'تقارير المبيعات', labelFr: 'Rapports ventes', visible: true, minRole: 'admin' },
      { id: 'reports', path: '/reports', icon: 'BarChart3', labelAr: 'التقارير', labelFr: 'Rapports', visible: true, minRole: 'admin' },
      { id: 'analytics', path: '/analytics', icon: 'BarChart3', labelAr: 'إحصائيات متقدمة', labelFr: 'Analyses', visible: true, minRole: 'admin' },
      { id: 'smart-reports', path: '/smart-reports', icon: 'Star', labelAr: 'تقارير ذكية', labelFr: 'Rapports IA', visible: true },
      { id: 'installments', path: '/installments', icon: 'CreditCard', labelAr: 'الأقساط', labelFr: 'Versements', visible: true },  // p270 sync
      { id: 'daily-report', path: '/daily-report', icon: 'Calendar', labelAr: 'التقرير اليومي', labelFr: 'Rapport Journalier', visible: true },  // p270 sync
      { id: 'auto-reports', path: '/auto-reports', icon: 'Calendar', labelAr: 'التقارير التلقائية', labelFr: 'Rapports auto', visible: true },  // p270 sync
      { id: 'commissions', path: '/commissions', icon: 'Percent', labelAr: 'العمولات', labelFr: 'Commissions', visible: true },  // p270 sync
      { id: 'marketplace', path: '/marketplace', icon: 'Globe', labelAr: 'السوق الموحد', labelFr: 'Marché', visible: true },  // p270 sync
    ]
  },
  {
    id: 'expenses',
    titleAr: 'المصاريف',
    titleFr: 'Dépenses',
    icon: 'Receipt',
    visible: true,
    isCustom: false,
    items: [
      { id: 'expenses', path: '/expenses', icon: 'Receipt', labelAr: 'المصاريف', labelFr: 'Dépenses', visible: true },
    ]
  },
  {
    id: 'finance',
    titleAr: 'المالية',
    titleFr: 'Finance',
    icon: 'Wallet',
    visible: true,
    isCustom: false,
    items: [
      { id: 'cash', path: '/cash', icon: 'Wallet', labelAr: 'إدارة المال', labelFr: 'Gestion caisse', visible: true, minRole: 'admin' },
      { id: 'debts', path: '/debts', icon: 'Receipt', labelAr: 'الديون', labelFr: 'Dettes', visible: true, minRole: 'admin' },
      { id: 'payments', path: '/payments', icon: 'CreditCard', labelAr: 'المدفوعات', labelFr: 'Paiements', visible: true },
      { id: 'tax-reports', path: '/tax-reports', icon: 'FileText', labelAr: 'الضرائب', labelFr: 'Taxes', visible: true },
      { id: 'currencies', path: '/currencies', icon: 'DollarSign', labelAr: 'العملات', labelFr: 'Devises', visible: true },
      { id: 'banking', path: '/banking', icon: 'DollarSign', labelAr: 'البنك', labelFr: 'Banque', visible: true },
      { id: 'ai-chat', path: '/ai-chat', icon: 'Star', labelAr: 'المحاسب الذكي', labelFr: 'Comptable IA', visible: true },
      { id: 'ai-agents', path: '/ai-agents', icon: 'Zap', labelAr: 'الوكلاء الذكيين', labelFr: 'Agents IA', visible: true },
      { id: 'robots', path: '/robots', icon: 'Zap', labelAr: 'الروبوتات', labelFr: 'Robots', visible: true },
      { id: 'partners', path: '/partners', icon: 'Handshake', labelAr: 'الشركاء والأرباح', labelFr: 'Associés & bénéfices', visible: true },  // p270 sync
      { id: 'accounting', path: '/accounting', icon: 'BookOpen', labelAr: 'ميزان المراجعة', labelFr: 'Balance de vérification', visible: true },  // p270 sync
    ]
  },
  {
    id: 'employees',
    titleAr: 'الموظفون',
    titleFr: 'Employés',
    icon: 'Users',
    visible: true,
    isCustom: false,
    items: [
      { id: 'employees', path: '/employees', icon: 'Users', labelAr: 'الموظفين', labelFr: 'Employés', visible: true, minRole: 'admin' },
      { id: 'payroll', path: '/payroll', icon: 'Wallet', labelAr: 'قسائم الرواتب', labelFr: 'Fiches de paie', visible: true },
      { id: 'workers', path: '/workers', icon: 'Users', labelAr: 'العمال', labelFr: 'Employés restaurant', visible: true },
      { id: 'employee-alerts', path: '/employee-alerts', icon: 'Bell', labelAr: 'تنبيهات الحدود', labelFr: 'Alertes', visible: true },
      { id: 'task-management', path: '/task-management', icon: 'ClipboardList', labelAr: 'المهام', labelFr: 'Tâches', visible: true },
      { id: 'employee-activity', path: '/employee-activity', icon: 'Activity', labelAr: 'سجل النشاط', labelFr: 'Activité', visible: true, minRole: 'admin' },  // p270 sync
    ]
  },
  {
    id: 'system-users',
    titleAr: 'مستخدمي النظام',
    titleFr: 'Utilisateurs système',
    icon: 'Shield',
    visible: true,
    isCustom: false,
    items: [
      { id: 'users', path: '/users', icon: 'Shield', labelAr: 'المستخدمين', labelFr: 'Utilisateurs', visible: true, minRole: 'admin' },
      { id: 'permissions', path: '/permissions', icon: 'Shield', labelAr: 'الصلاحيات', labelFr: 'Permissions', visible: true, minRole: 'admin' },
      { id: 'sales-permissions', path: '/settings/sales-permissions', icon: 'Shield', labelAr: 'صلاحيات المبيعات', labelFr: 'Perm. ventes', visible: true, minRole: 'admin' },
    ]
  },
  {
    id: 'services',
    titleAr: 'خدمة شحن رصيد الجوال',
    titleFr: 'Recharge mobile',
    icon: 'Smartphone',
    visible: true,
    isCustom: false,
    items: [
      { id: 'services', path: '/services', icon: 'Store', labelAr: 'الخدمات', labelFr: 'Services', visible: true },
      { id: 'services-flexy', path: '/services/flexy', icon: 'Smartphone', labelAr: 'فليكسي', labelFr: 'Flexy', visible: true, minRole: 'cashier' },
      { id: 'services-idoom', path: '/services/idoom', icon: 'Zap', labelAr: 'أيدوم', labelFr: 'Idoom', visible: true, minRole: 'cashier' },
      { id: 'services-cards', path: '/services/cards', icon: 'CreditCard', labelAr: 'بطاقات', labelFr: 'Cartes', visible: true, minRole: 'cashier' },
      { id: 'services-operations', path: '/services/operations', icon: 'Clock', labelAr: 'العمليات', labelFr: 'Opérations', visible: true, minRole: 'cashier' },
      { id: 'services-profits', path: '/services/profits', icon: 'DollarSign', labelAr: 'الأرباح', labelFr: 'Profits', visible: true },
      { id: 'services-transfers', path: '/services/transfers', icon: 'Receipt', labelAr: 'التحويلات', labelFr: 'Transferts', visible: true },
      { id: 'services-directory', path: '/services/directory', icon: 'Users', labelAr: 'الدليل', labelFr: 'Annuaire', visible: true },
      { id: 'recharge', path: '/recharge', icon: 'Smartphone', labelAr: 'تعبئة', labelFr: 'Recharge', visible: true, minRole: 'cashier' },
      { id: 'wallet-management', path: '/wallet-management', icon: 'Wallet', labelAr: 'المحفظة', labelFr: 'Portefeuille', visible: true },
      { id: 'sim-management', path: '/sim-management', icon: 'Zap', labelAr: 'إدارة الشرائح', labelFr: 'Gestion SIM', visible: true, minRole: 'admin' },
      { id: 'telecom-stock', path: '/telecom-stock', icon: 'Package', labelAr: 'مخزون الشحن', labelFr: 'Stock recharge', visible: true, minRole: 'admin' },
      { id: 'margin-rules', path: '/margin-rules', icon: 'Percent', labelAr: 'هوامش الأسعار', labelFr: 'Marges', visible: true, minRole: 'admin' },  // p270 sync
    ]
  },
  {
    id: 'digital-panel',
    titleAr: 'الخدمات الرقمية (IPTV)',
    titleFr: 'Services digitaux (IPTV)',
    icon: 'Tv',
    visible: true,
    isCustom: false,
    items: [
      { id: 'digital-panel', path: '/digital-panel', icon: 'Tv', labelAr: 'لوحة البانل', labelFr: 'Tableau de bord', visible: true },
      { id: 'digital-panel-subscriptions', path: '/digital-panel/subscriptions', icon: 'Tv', labelAr: 'الاشتراكات', labelFr: 'Abonnements', visible: true },
      { id: 'digital-panel-resellers', path: '/digital-panel/resellers', icon: 'Users', labelAr: 'الموزّعون', labelFr: 'Revendeurs', visible: true },
      { id: 'digital-panel-services', path: '/digital-panel/services', icon: 'Boxes', labelAr: 'كتالوج الخدمات', labelFr: 'Catalogue', visible: true },
      { id: 'digital-services', path: '/digital-services', icon: 'Boxes', labelAr: 'إدارة الخدمات', labelFr: 'Gestion services', visible: true },
      { id: 'digital-admin', path: '/digital-admin', icon: 'Shield', labelAr: 'إدارة البانل', labelFr: 'Admin panel', visible: true },
    ]
  },
  {
    id: 'repairs',
    titleAr: 'الصيانة',
    titleFr: 'Réparations',
    icon: 'Wrench',
    visible: true,
    isCustom: false,
    items: [
      { id: 'repairs', path: '/repairs', icon: 'Wrench', labelAr: 'الصيانة', labelFr: 'Réparations', visible: true },
      { id: 'repairs-new', path: '/repairs/new', icon: 'Smartphone', labelAr: 'استقبال جهاز', labelFr: 'Réception', visible: true },
      { id: 'defective-goods', path: '/defective-goods', icon: 'Package', labelAr: 'بضائع معيبة', labelFr: 'Défectueux', visible: true },
      { id: 'repairs-parts', path: '/repairs/parts', icon: 'Package', labelAr: 'قطع الغيار', labelFr: 'Pièces', visible: true },  // p270 sync
    ]
  },
  {
    id: 'ecommerce',
    titleAr: 'التجارة الإلكترونية',
    titleFr: 'E-commerce',
    icon: 'Store',
    visible: true,
    isCustom: false,
    items: [
      { id: 'ecom-hub', path: '/ecom-hub', icon: 'Inbox', labelAr: 'صندوق الطلبات الموحَّد', labelFr: 'Boîte unifiée', visible: true, minRole: 'admin' },  // p270 sync
    ]
  },
  {
    id: 'shipping',
    titleAr: 'خدمة الشحن والتوصيل',
    titleFr: 'Livraison',
    icon: 'Truck',
    visible: true,
    isCustom: false,
    items: [
    ]
  },
  {
    id: 'rental',
    titleAr: 'الكراء',
    titleFr: 'Location',
    icon: 'KeyRound',
    visible: true,
    isCustom: false,
    items: [
      { id: 'rentals', path: '/rentals', icon: 'KeyRound', labelAr: 'الكراء', labelFr: 'Location', visible: true },
    ]
  },
  {
    id: 'production',
    titleAr: 'الإنتاج',
    titleFr: 'Production',
    icon: 'Factory',
    visible: true,
    isCustom: false,
    items: [
      { id: 'production', path: '/production', icon: 'Factory', labelAr: 'الإنتاج', labelFr: 'Production', visible: true },
      { id: 'cost-control', path: '/cost-control', icon: 'BarChart3', labelAr: 'التكاليف والربحية', labelFr: 'Coûts & rentabilité', visible: true, minRole: 'admin' },
    ]
  },
  {
    id: 'restaurant',
    titleAr: 'المطعم',
    titleFr: 'Restaurant',
    icon: 'UtensilsCrossed',
    visible: true,
    isCustom: false,
    items: [
      { id: 'kitchen', path: '/kitchen', icon: 'UtensilsCrossed', labelAr: 'شاشة المطبخ', labelFr: 'Cuisine', visible: true },
      { id: 'tables', path: '/tables', icon: 'UtensilsCrossed', labelAr: 'خريطة الطاولات', labelFr: 'Tables', visible: true },
      { id: 'waiter', path: '/waiter', icon: 'ChefHat', labelAr: 'واجهة النادل', labelFr: 'Serveur', visible: true },
      { id: 'neighbors', path: '/neighbors', icon: 'Store', labelAr: 'الجيران B2B', labelFr: 'Voisins B2B', visible: true },
      { id: 'restaurant-pos', path: '/restaurant-pos', icon: 'UtensilsCrossed', labelAr: 'POS المطعم', labelFr: 'POS Resto', visible: true },
      { id: 'delivery', path: '/delivery', icon: 'Bike', labelAr: 'طلبات التوصيل', labelFr: 'Livraisons', visible: true },
    ]
  },
  {
    id: 'bookings',
    titleAr: 'الحجوزات',
    titleFr: 'Réservations',
    icon: 'CalendarCheck',
    visible: true,
    isCustom: false,
    items: [
      { id: 'bookings', path: '/bookings', icon: 'CalendarCheck', labelAr: 'الحجوزات العامة', labelFr: 'Réservations', visible: true },
    ]
  },
  {
    id: 'settings',
    titleAr: 'الإعدادات',
    titleFr: 'Paramètres',
    icon: 'Settings',
    visible: true,
    isCustom: false,
    items: [
      { id: 'settings', path: '/settings', icon: 'Settings', labelAr: 'الإعدادات', labelFr: 'Paramètres', visible: true, minRole: 'admin' },
      { id: 'kyc', path: '/kyc', icon: 'ShieldCheck', labelAr: 'توثيق الهوية', labelFr: 'Vérification identité', visible: true, minRole: 'admin' },
      { id: 'backup-system', path: '/backup-system', icon: 'Shield', labelAr: 'النسخ الاحتياطي', labelFr: 'Sauvegardes', visible: true },
      { id: 'data-import-export', path: '/data-import-export', icon: 'FileText', labelAr: 'استيراد/تصدير', labelFr: 'Import/Export', visible: true },
      { id: 'legacy-migration', path: '/legacy-migration', icon: 'Database', labelAr: 'الترحيل من نظام قديم', labelFr: 'Migration ancien système', visible: true },
      { id: 'motherboard', path: '/motherboard', icon: 'Settings', labelAr: 'اللوحة الأم', labelFr: 'Carte mère', visible: true, minRole: 'super_admin' },
      { id: 'sidebar-settings', path: '/settings/sidebar', icon: 'LayoutDashboard', labelAr: 'ترتيب القائمة', labelFr: 'Ordre menu', visible: true, minRole: 'admin' },
      { id: 'import-wizard', path: '/import-wizard', icon: 'Sparkles', labelAr: 'الاستيراد الذكي', labelFr: 'Import intelligent', visible: true },  // p270 sync
      { id: 'settings-datetime', path: '/settings/datetime', icon: 'Clock', labelAr: 'التاريخ والوقت', labelFr: 'Date & heure', visible: true },  // p270 sync
      { id: 'settings-printing-template-editor', path: '/settings/printing/template-editor', icon: 'FileText', labelAr: 'قوالب الطباعة', labelFr: 'Modèles impression', visible: true, minRole: 'admin' },  // p270 sync
      { id: 'features', path: '/features', icon: 'Key', labelAr: 'إدارة الميزات', labelFr: 'Gestion fonctionnalités', visible: true, minRole: 'admin' },  // p270 sync
      { id: 'integrations', path: '/integrations', icon: 'KeyRound', labelAr: 'مركز التكاملات', labelFr: 'Intégrations', visible: true, minRole: 'admin' },
      { id: 'screens', path: '/screens', icon: 'Tv', labelAr: 'شاشات العرض', labelFr: 'Écrans TV', visible: true },
      { id: 'screen-recording', path: '/screen-recording', icon: 'Cctv', labelAr: 'تسجيل الشاشة (DVR)', labelFr: 'Enregistrement écran', visible: true },
    ]
  },
  {
    id: 'messages-notifications',
    titleAr: 'الرسائل والإشعارات',
    titleFr: 'Messages & Notifications',
    icon: 'Bell',
    visible: true,
    isCustom: false,
    items: [
      { id: 'whatsapp', path: '/whatsapp', icon: 'MessageSquare', labelAr: 'WhatsApp', labelFr: 'WhatsApp', visible: true },  // p270 sync
      { id: 'notifications', path: '/notifications', icon: 'Bell', labelAr: 'الإشعارات', labelFr: 'Notifications', visible: true },
      { id: 'smart-notifications', path: '/smart-notifications', icon: 'Bell', labelAr: 'إشعارات ذكية', labelFr: 'Notif. IA', visible: true },
      { id: 'email-notifications', path: '/email-notifications', icon: 'FileText', labelAr: 'إشعارات البريد', labelFr: 'Email', visible: true, minRole: 'admin' },
      { id: 'internal-chat', path: '/internal-chat', icon: 'Users', labelAr: 'الدردشة', labelFr: 'Chat', visible: true },
      { id: 'support', path: '/support', icon: 'LifeBuoy', labelAr: 'تذاكر الدعم', labelFr: 'Support', visible: true },  // p270 sync
    ]
  },
];

export default defaultMenuSections;
