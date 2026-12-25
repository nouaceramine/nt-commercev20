import { defaultMenuSections } from '../../config/sidebarMenu';
import { buildSidebarReorderPayload, mergeSidebarSections } from '../sidebarOrder';

const iconMap = { Package: 'PackageIcon', BarChart3: 'ChartIcon' };
const fallbackIcon = 'PackageIcon';

const runtimeItem = (path, label = path) => ({ path, label, icon: 'RuntimeIcon' });
const savedItem = (path, visible = true) => ({
  id: path,
  path,
  icon: 'Package',
  labelAr: `عربي ${path}`,
  labelFr: `FR ${path}`,
  visible,
});
const savedSection = (id, items, extra = {}) => ({
  id,
  titleAr: `قسم ${id}`,
  titleFr: `Section ${id}`,
  icon: 'Package',
  visible: true,
  isCustom: false,
  items,
  ...extra,
});

const merge = (defaultSections, savedOrder) => mergeSidebarSections({
  defaultSections,
  savedOrder,
  language: 'ar',
  iconMap,
  fallbackIcon,
});

describe('P655 sidebar compatibility merge', () => {
  test('appends cost control to a legacy saved order without moving old items', () => {
    const defaults = [{
      id: 'production',
      title: 'الإنتاج',
      items: [runtimeItem('/production', 'الإنتاج'), runtimeItem('/cost-control', 'التكاليف والربحية')],
    }];
    const saved = [savedSection('production', [savedItem('/production')])];

    const result = merge(defaults, saved);
    expect(result[0].items.map(item => item.path)).toEqual(['/production', '/cost-control']);
    expect(result[0].items[1].label).toBe('التكاليف والربحية');
  });

  test('keeps custom item order and appends only genuinely new defaults', () => {
    const defaults = [{
      id: 'products',
      title: 'المنيو والمخزون',
      items: [runtimeItem('/products'), runtimeItem('/production'), runtimeItem('/cost-control')],
    }];
    const saved = [savedSection('products', [savedItem('/production'), savedItem('/products')])];

    const result = merge(defaults, saved);
    expect(result[0].items.map(item => item.path)).toEqual(['/production', '/products', '/cost-control']);
  });

  test('does not resurrect a hidden item or unhide a fully hidden section', () => {
    const defaults = [{
      id: 'production',
      title: 'الإنتاج',
      items: [runtimeItem('/production'), runtimeItem('/cost-control')],
    }];

    const oneVisible = merge(defaults, [savedSection('production', [
      savedItem('/production'),
      savedItem('/cost-control', false),
    ])]);
    expect(oneVisible[0].items.map(item => item.path)).toEqual(['/production']);

    const allHidden = merge(defaults, [savedSection('production', [
      savedItem('/production', false),
      savedItem('/cost-control', false),
    ])]);
    expect(allHidden).toEqual([]);
  });

  test('cannot re-add an item removed by a feature or role gate', () => {
    const filteredDefaults = [{
      id: 'production',
      title: 'الإنتاج',
      items: [runtimeItem('/production')],
    }];
    const saved = [savedSection('production', [savedItem('/production'), savedItem('/cost-control')])];

    const result = merge(filteredDefaults, saved);
    expect(result[0].items.map(item => item.path)).toEqual(['/production']);
  });

  test('appends a new default section after saved and custom sections', () => {
    const defaults = [
      { id: 'home', title: 'الرئيسية', items: [runtimeItem('/')] },
      { id: 'production', title: 'الإنتاج', items: [runtimeItem('/cost-control', 'التكاليف والربحية')] },
    ];
    const saved = [
      savedSection('home', [savedItem('/')]),
      savedSection('my-links', [savedItem('/custom')], { isCustom: true }),
    ];

    const result = merge(defaults, saved);
    expect(result.map(section => section.id)).toEqual(['home', 'my-links', 'production']);
    expect(result[2].items[0].label).toBe('التكاليف والربحية');
  });
});

describe('P655 inline reorder persistence', () => {
  test('saves restaurant cost control with canonical bilingual metadata', () => {
    const savedOrder = [savedSection('products', [
      savedItem('/products'),
      savedItem('/inventory-count', false),
    ])];
    const uiSections = [{
      id: 'products',
      items: [
        { path: '/cost-control' },
        { path: '/products' },
      ],
    }];

    const payload = buildSidebarReorderPayload({
      uiSections,
      savedOrder,
      canonicalSections: defaultMenuSections,
    });
    const products = payload.find(section => section.id === 'products');
    expect(products.items.map(item => item.path)).toEqual([
      '/cost-control',
      '/products',
      '/inventory-count',
    ]);
    expect(products.items[0]).toMatchObject({
      path: '/cost-control',
      icon: 'BarChart3',
      labelAr: 'التكاليف والربحية',
      labelFr: 'Coûts & rentabilité',
      visible: true,
    });
    expect(products.items[2].visible).toBe(false);
  });

  test('preserves saved sections absent from the filtered UI', () => {
    const hiddenSection = savedSection('settings', [savedItem('/settings')], { visible: false });
    const payload = buildSidebarReorderPayload({
      uiSections: [{ id: 'products', items: [{ path: '/products' }] }],
      savedOrder: [savedSection('products', [savedItem('/products')]), hiddenSection],
      canonicalSections: defaultMenuSections,
    });

    const settings = payload.find(section => section.id === 'settings');
    expect(settings.visible).toBe(false);
    expect(settings.items[0].path).toBe('/settings');
  });
});
