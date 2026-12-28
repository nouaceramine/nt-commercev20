// Pure sidebar merge/persistence helpers. Saved order customizes existing
// entries; it must never remove newly released defaults or bypass the already
// filtered default navigation (feature flags and role gates).
export const dedupeSidebarSections = (sections) => sections.map(section => ({
  ...section,
  items: Array.from(new Map(section.items.map(item => [item.path, item])).values()),
}));

export function mergeSidebarSections({
  defaultSections,
  savedOrder,
  language,
  iconMap,
  fallbackIcon,
  catalogSections = [],
}) {
  const defaults = Array.isArray(defaultSections) ? defaultSections : [];
  const saved = Array.isArray(savedOrder) ? savedOrder : [];
  if (saved.length === 0) return dedupeSidebarSections(defaults);

  const defaultMap = {};
  defaults.forEach(section => { defaultMap[section.id] = section; });
  // Feature/role-filtered general catalog: rescues saved built-in sections that
  // a simplified sector layout omits from its defaults (e.g. restaurant sidebar
  // dropping a saved 'customers' or 'employees' section). Still gate-safe.
  const catalogMap = {};
  (Array.isArray(catalogSections) ? catalogSections : []).forEach(section => {
    if (!defaultMap[section.id]) catalogMap[section.id] = section;
  });

  const built = saved
    .filter(customSection => customSection.visible !== false)
    .map(customSection => {
      const defaultSection = defaultMap[customSection.id] || catalogMap[customSection.id];
      if (defaultSection) {
        const savedItems = Array.isArray(customSection.items) ? customSection.items : [];
        const savedPaths = new Set(savedItems.map(item => item.path));
        const customItemPaths = [...new Set(
          savedItems
            .filter(item => item.visible !== false)
            .map(item => item.path)
        )];

        // Saved visible items keep their exact order. New default items absent
        // from the saved payload are appended; saved hidden items stay hidden.
        const orderedItems = customItemPaths
          .map(path => defaultSection.items.find(item => item.path === path))
          .filter(Boolean);
        const newDefaultItems = defaultSection.items.filter(item => !savedPaths.has(item.path));

        return {
          ...defaultSection,
          title: language === 'ar' ? customSection.titleAr : customSection.titleFr,
          icon: iconMap[customSection.icon] || defaultSection.icon,
          items: [...orderedItems, ...newDefaultItems],
        };
      }

      // A built-in section absent from filtered defaults is feature/role gated.
      // Never recreate it from saved data, which would bypass those gates.
      if (!customSection.isCustom) return null;

      return {
        id: customSection.id,
        title: language === 'ar' ? customSection.titleAr : customSection.titleFr,
        icon: iconMap[customSection.icon] || fallbackIcon,
        items: (customSection.items || [])
          .filter(item => item.visible !== false)
          .map(item => ({
            path: item.path,
            icon: iconMap[item.icon] || fallbackIcon,
            label: language === 'ar' ? item.labelAr : item.labelFr,
          })),
      };
    })
    .filter(Boolean)
    .filter(section => section.items.length > 0);

  const dedupedBuilt = dedupeSidebarSections(built);
  if (dedupedBuilt.length === 0) {
    const hasResolvableSavedSection = saved.some(
      customSection => defaultMap[customSection.id] || catalogMap[customSection.id] || customSection.isCustom === true
    );
    if (!hasResolvableSavedSection) return dedupeSidebarSections(defaults);
  }

  // The same compatibility rule applies to a whole section introduced after
  // the user last saved: append it after the saved sections, after gating.
  const savedSectionIds = new Set(saved.map(section => section.id));
  const newDefaultSections = defaults.filter(section => !savedSectionIds.has(section.id));
  return dedupeSidebarSections([...dedupedBuilt, ...newDefaultSections]);
}

export function buildSidebarReorderPayload({ uiSections, savedOrder, canonicalSections }) {
  const canonById = {};
  const canonicalItemByPath = {};
  canonicalSections.forEach(section => {
    canonById[section.id] = section;
    (section.items || []).forEach(item => {
      // Sector-specific sidebars can place a canonical item in another section
      // (for example /cost-control under restaurant "products"). Keep its
      // bilingual label and icon instead of persisting the raw path as label.
      if (!canonicalItemByPath[item.path]) canonicalItemByPath[item.path] = item;
    });
  });

  const base = (Array.isArray(savedOrder) && savedOrder.length && savedOrder[0]?.items)
    ? savedOrder
    : canonicalSections;
  const baseById = {};
  base.forEach(section => { baseById[section.id] = section; });

  const cloneItem = item => ({
    id: item.id || item.path,
    path: item.path,
    icon: item.icon || 'Package',
    labelAr: item.labelAr,
    labelFr: item.labelFr,
    visible: item.visible !== false,
  });

  const buildSection = (sectionId, uiItemPaths) => {
    const def = baseById[sectionId] || canonById[sectionId];
    if (!def) return null;
    const baseItems = def.items || [];
    const byPath = {};
    baseItems.forEach(item => { byPath[item.path] = item; });
    const canonByPath = {};
    (canonById[sectionId]?.items || []).forEach(item => { canonByPath[item.path] = item; });

    let orderedItems;
    if (uiItemPaths && uiItemPaths.length) {
      const uiSet = new Set(uiItemPaths);
      const head = uiItemPaths.map(path => {
        const src = byPath[path] || canonByPath[path] || canonicalItemByPath[path];
        return src
          ? { ...cloneItem(src), visible: true }
          : { id: path, path, icon: 'Package', labelAr: path, labelFr: path, visible: true };
      });
      // Hidden / feature-gated saved items keep their order and visibility.
      const tail = baseItems.filter(item => !uiSet.has(item.path)).map(cloneItem);
      orderedItems = [...head, ...tail];
    } else {
      orderedItems = baseItems.map(cloneItem);
    }

    return {
      id: def.id,
      titleAr: def.titleAr,
      titleFr: def.titleFr,
      icon: def.icon || 'Package',
      visible: def.visible !== false,
      isCustom: def.isCustom || false,
      items: orderedItems,
    };
  };

  const uiSectionIds = uiSections.map(section => section.id);
  const uiItemPathsBySection = {};
  uiSections.forEach(section => {
    uiItemPathsBySection[section.id] = section.items.map(item => item.path);
  });

  const payload = [];
  uiSectionIds.forEach(id => {
    const section = buildSection(id, uiItemPathsBySection[id]);
    if (section) payload.push(section);
  });
  base.forEach(section => {
    if (!uiSectionIds.includes(section.id)) {
      const builtSection = buildSection(section.id, null);
      if (builtSection) payload.push(builtSection);
    }
  });
  canonicalSections.forEach(section => {
    if (!uiSectionIds.includes(section.id) && !baseById[section.id]) {
      const builtSection = buildSection(section.id, null);
      if (builtSection) payload.push(builtSection);
    }
  });
  return payload;
}
