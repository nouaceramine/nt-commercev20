// P677 Wave 4: generate canonical sidebarMenu.js from Layout.js + preserved bilingual/minRole metadata.
const fs = require('fs');
const path = require('path');
const { parse } = require('@babel/parser');

const feRoot = process.argv[2] || '/opt/ntcommerce-staging/frontend';
const layoutSrc = fs.readFileSync(path.join(feRoot, 'src/components/Layout.js'), 'utf8');
const appSrc = fs.readFileSync(path.join(feRoot, 'src/App.js'), 'utf8');
const oldMenuSrc = fs.readFileSync(path.join(feRoot, 'src/config/sidebarMenu.js'), 'utf8');

const LABEL_OVERRIDES = {
  '/ecom-hub': ['مركز التجارة الإلكترونية', 'E-Commerce Hub'],
  '/ecom-hub/store': ['المتجر الإلكتروني', 'Boutique en ligne'],
  '/ecom-hub/channels': ['قنوات البيع والتكاملات', 'Canaux & Intégrations'],
  '/ecom-hub/shipping': ['الشحن الموحّد', 'Livraison unifiée'],
};

const plugins = ['jsx', 'classProperties', 'optionalChaining', 'nullishCoalescingOperator'];
const layoutAst = parse(layoutSrc, { sourceType: 'module', plugins });
const appAst = parse(appSrc, { sourceType: 'module', plugins });
const oldMenuAst = parse(oldMenuSrc, { sourceType: 'module', plugins });

function findArray(ast, name) {
  let result = null;
  (function walk(n) {
    if (!n || typeof n !== 'object' || result) return;
    if (n.type === 'VariableDeclarator' && n.id?.name === name && n.init?.type === 'ArrayExpression') { result = n.init; return; }
    for (const v of Object.values(n)) { if (Array.isArray(v)) v.forEach(walk); else if (v && typeof v === 'object') walk(v); }
  })(ast.program);
  if (!result) throw new Error('Missing array ' + name);
  return result;
}

function prop(obj, key) {
  return (obj.properties || []).find(p => p.type === 'ObjectProperty' && (p.key.name === key || p.key.value === key));
}
function strVal(obj, key) {
  const p = prop(obj, key);
  if (!p) return undefined;
  const v = p.value;
  if (v.type === 'StringLiteral') return v.value;
  if (v.type === 'NullLiteral') return null;
  return undefined;
}
function identName(obj, key) {
  const p = prop(obj, key);
  if (!p) return undefined;
  if (p.value.type === 'Identifier') return p.value.name;
  if (p.value.type === 'StringLiteral') return p.value.value;
  return undefined;
}

// Admin-only routes from App.js (exact logic of sidebarMenuCoverage.test.js)
const adminOnlyRoutes = new Set();
(function collect(node) {
  if (!node || typeof node !== 'object') return;
  const isRoute = node.type === 'JSXElement' && node.openingElement?.name?.name === 'Route';
  if (isRoute) {
    const pathAttribute = node.openingElement.attributes.find(a => a.type === 'JSXAttribute' && a.name.name === 'path');
    let adminOnly = false;
    (function findGuard(child) {
      if (!child || typeof child !== 'object') return;
      if (child.type === 'JSXElement' && child.openingElement?.name?.name === 'ProtectedRoute') {
        adminOnly = adminOnly || child.openingElement.attributes.some(a => a.type === 'JSXAttribute' && a.name.name === 'adminOnly');
      }
      for (const v of Object.values(child)) { if (Array.isArray(v)) v.forEach(findGuard); else if (v && typeof v === 'object') findGuard(v); }
    })(node);
    if (adminOnly && pathAttribute?.value?.value) adminOnlyRoutes.add(pathAttribute.value.value);
    return;
  }
  for (const v of Object.values(node)) { if (Array.isArray(v)) v.forEach(collect); else if (v && typeof v === 'object') collect(v); }
})(appAst.program);

// Old canonical metadata maps
const oldMenuNode = (function findExportDefaultOrVar() {
  const arr = findArray(oldMenuAst, 'defaultMenuSections');
  return arr;
})();
const oldSecById = {};
const oldItemByPath = {};
for (const s of oldMenuNode.elements) {
  if (s.type !== 'ObjectExpression') continue;
  const id = strVal(s, 'id');
  oldSecById[id] = s;
  const itemsProp = prop(s, 'items')?.value;
  if (itemsProp?.type !== 'ArrayExpression') continue;
  for (const it of itemsProp.elements) {
    if (it?.type !== 'ObjectExpression') continue;
    const pth = strVal(it, 'path');
    if (pth) oldItemByPath[pth] = it;
  }
}

function extractLayoutSections(varName) {
  const arr = findArray(layoutAst, varName);
  const out = [];
  for (const el of arr.elements) {
    if (el?.type !== 'ObjectExpression') continue;
    const id = strVal(el, 'id');
    const itemsNode = prop(el, 'items')?.value;
    const items = [];
    const seen = new Set();
    (function walkItems(n) {
      if (!n || typeof n !== 'object') return;
      if (n.type === 'ObjectExpression') {
        const pth = strVal(n, 'path');
        if (typeof pth === 'string' && pth.startsWith('/') && !seen.has(pth)) {
          seen.add(pth);
          const lbl = prop(n, 'label');
          let la = null, lf = null;
          if (lbl && lbl.value.type === 'StringLiteral') { la = lbl.value.value; lf = lbl.value.value; }
          if (lbl && lbl.value.type === 'ConditionalExpression' && lbl.value.consequent.type === 'StringLiteral' && lbl.value.alternate.type === 'StringLiteral') { la = lbl.value.consequent.value; lf = lbl.value.alternate.value; }
          items.push({ path: pth, featureKey: strVal(n, 'featureKey') || null, subFeature: strVal(n, 'subFeature') || null, labelAr: la, labelFr: lf });
        }
      }
      for (const v of Object.values(n)) { if (Array.isArray(v)) v.forEach(walkItems); else if (v && typeof v === 'object') walkItems(v); }
    })(itemsNode);
    out.push({ id, featureKey: strVal(el, 'featureKey') || null, iconName: identName(el, 'icon'), items });
  }
  return out;
}

function buildCanonical(layoutSecs) {
  const result = [];
  for (const ls of layoutSecs) {
    const oldS = oldSecById[ls.id];
    const items = [];
    for (const it of ls.items) {
      const oldI = oldItemByPath[it.path] || {};
      let minRole = strVal(oldI, 'minRole');
      // Align minRole === 'admin' strictly with ProtectedRoute adminOnly (Wave 4 truth).
      if (adminOnlyRoutes.has(it.path)) minRole = 'admin';
      else if (minRole === 'admin') minRole = undefined;
      const item = {
        id: strVal(oldI, 'id') || it.path.replace(/^\//, '').replace(/\//g, '-') || 'dashboard',
        path: it.path,
        icon: strVal(oldI, 'icon') || 'Package',
        labelAr: LABEL_OVERRIDES[it.path] ? LABEL_OVERRIDES[it.path][0] : (it.labelAr || strVal(oldI, 'labelAr') || it.path),
        labelFr: LABEL_OVERRIDES[it.path] ? LABEL_OVERRIDES[it.path][1] : (it.labelFr || strVal(oldI, 'labelFr') || it.path),
        visible: true,
      };
      if (minRole) item.minRole = minRole;
      if (it.featureKey) item.featureKey = it.featureKey;
      if (it.subFeature) item.subFeature = it.subFeature;
      items.push(item);
    }
    const sec = {
      id: ls.id,
      titleAr: oldS ? strVal(oldS, 'titleAr') : ls.id,
      titleFr: oldS ? strVal(oldS, 'titleFr') : ls.id,
      icon: oldS ? (strVal(oldS, 'icon') || ls.iconName || 'Package') : (ls.iconName || 'Package'),
      visible: true,
      isCustom: false,
    };
    if (ls.featureKey) sec.featureKey = ls.featureKey;
    sec.items = items;
    result.push(sec);
  }
  return result;
}

const defaultMenuSections = buildCanonical(extractLayoutSections('tenantNavSections'));
const restoMenuSections = buildCanonical(extractLayoutSections('restoNavSections'));
// Ensure resto-only canonical items (e.g. /costs, /extras-manager) also exist in defaultMenuSections
// so coverage/canonical lookup is complete (featureKey metadata prevents misuse on general menus).
for (const rs of restoMenuSections) {
  const target = defaultMenuSections.find(d => d.id === rs.id);
  if (!target) continue;
  for (const it of rs.items) {
    if (!target.items.some(ti => ti.path === it.path)) target.items.push({ ...it });
  }
}

const outSrc = `// Canonical sidebar menu manifest — generated from Layout.js by P677 Wave 4 generator.
// Feeds SidebarSettingsPage, SidebarReorder and cashierAccess. Layout mirrors these sections/ids.
export const defaultMenuSections = ${JSON.stringify(defaultMenuSections, null, 2)};

export const restoMenuSections = ${JSON.stringify(restoMenuSections, null, 2)};

// Sector-aware canonical sections for editor / inline reorder (matches Layout's merge pool).
export function getMenuSectionsForBusinessType(businessType) {
  const bt = String(businessType || '').toLowerCase();
  if (bt === 'restaurant' || bt === 'pizzeria') {
    const restoIds = new Set(restoMenuSections.map(s => s.id));
    const restoPaths = new Set(restoMenuSections.flatMap(s => s.items.map(i => i.path)));
    const extras = defaultMenuSections
      .filter(s => !restoIds.has(s.id))
      .map(s => ({ ...s, items: s.items.filter(i => !restoPaths.has(i.path)) }))
      .filter(s => s.items.length > 0);
    return [...restoMenuSections, ...extras];
  }
  return defaultMenuSections;
}

export default defaultMenuSections;
`;

fs.writeFileSync(path.join(feRoot, 'src/config/sidebarMenu.js'), outSrc, 'utf8');
console.log('Wrote sidebarMenu.js with', defaultMenuSections.length, 'general sections and', restoMenuSections.length, 'resto sections; adminOnlyRoutes=', adminOnlyRoutes.size);
