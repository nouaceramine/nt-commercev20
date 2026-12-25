import fs from 'fs';
import path from 'path';
import { parse } from '@babel/parser';
import { defaultMenuSections } from '../sidebarMenu';

const source = fs.readFileSync(path.join(__dirname, '../../components/Layout.js'), 'utf8');
const ast = parse(source, {
  sourceType: 'module',
  plugins: ['jsx', 'classProperties', 'optionalChaining', 'nullishCoalescingOperator'],
});

const property = (object, name) => (object.properties || []).find(
  prop => prop.type === 'ObjectProperty' && (prop.key.name === name || prop.key.value === name)
);
const stringValue = (object, name) => property(object, name)?.value?.value;

function findArray(variableName) {
  let result = null;
  function walk(node) {
    if (!node || typeof node !== 'object' || result) return;
    if (node.type === 'VariableDeclarator' && node.id?.name === variableName && node.init?.type === 'ArrayExpression') {
      result = node.init;
      return;
    }
    Object.values(node).forEach(value => {
      if (Array.isArray(value)) value.forEach(walk);
      else if (value && typeof value === 'object') walk(value);
    });
  }
  walk(ast.program);
  if (!result) throw new Error(`Missing ${variableName}`);
  return result;
}

function itemPaths(itemsNode) {
  const paths = [];
  function walk(node) {
    if (!node || typeof node !== 'object') return;
    if (node.type === 'ObjectExpression') {
      const value = stringValue(node, 'path');
      if (typeof value === 'string' && value.startsWith('/')) paths.push(value);
    }
    Object.values(node).forEach(value => {
      if (Array.isArray(value)) value.forEach(walk);
      else if (value && typeof value === 'object') walk(value);
    });
  }
  walk(itemsNode);
  return paths;
}

function layoutSections(variableName) {
  return findArray(variableName).elements.filter(element => element?.type === 'ObjectExpression').map(section => ({
    id: stringValue(section, 'id'),
    paths: itemPaths(property(section, 'items')?.value),
  }));
}

const canonicalSections = defaultMenuSections.map(section => ({
  id: section.id,
  paths: section.items.map(item => item.path),
}));
const canonicalPaths = new Set(canonicalSections.flatMap(section => section.paths));

const appAst = parse(fs.readFileSync(path.join(__dirname, '../../App.js'), 'utf8'), {
  sourceType: 'module',
  plugins: ['jsx', 'classProperties', 'optionalChaining', 'nullishCoalescingOperator'],
});
const adminOnlyRoutes = new Set();
function collectAdminOnlyRoutes(node, insideProtectedRoute = false) {
  if (!node || typeof node !== 'object') return;
  const isRoute = node.type === 'JSXElement' && node.openingElement?.name?.name === 'Route';
  const isProtected = node.type === 'JSXElement' && node.openingElement?.name?.name === 'ProtectedRoute';
  if (isRoute) {
    const pathAttribute = node.openingElement.attributes.find(
      attribute => attribute.type === 'JSXAttribute' && attribute.name.name === 'path'
    );
    let adminOnly = false;
    function findGuard(child) {
      if (!child || typeof child !== 'object') return;
      if (child.type === 'JSXElement' && child.openingElement?.name?.name === 'ProtectedRoute') {
        adminOnly = adminOnly || child.openingElement.attributes.some(
          attribute => attribute.type === 'JSXAttribute' && attribute.name.name === 'adminOnly'
        );
      }
      Object.values(child).forEach(value => {
        if (Array.isArray(value)) value.forEach(findGuard);
        else if (value && typeof value === 'object') findGuard(value);
      });
    }
    findGuard(node);
    if (adminOnly && pathAttribute?.value?.value) adminOnlyRoutes.add(pathAttribute.value.value);
    return;
  }
  Object.values(node).forEach(value => {
    if (Array.isArray(value)) value.forEach(child => collectAdminOnlyRoutes(child, insideProtectedRoute || isProtected));
    else if (value && typeof value === 'object') collectAdminOnlyRoutes(value, insideProtectedRoute || isProtected);
  });
}
collectAdminOnlyRoutes(appAst.program);

describe('canonical sidebar coverage', () => {
  test.each(['tenantNavSections', 'restoNavSections'])('%s has no missing or ambiguous item', variableName => {
    const missing = [];
    for (const section of layoutSections(variableName)) {
      for (const itemPath of section.paths) {
        if (!canonicalPaths.has(itemPath)) missing.push(`${section.id}:${itemPath}`);
      }
    }
    expect(missing).toEqual([]);
  });

  test('general items resolve in the same section as the real sidebar', () => {
    const mismatches = [];
    for (const section of layoutSections('tenantNavSections')) {
      for (const itemPath of section.paths) {
        const matching = canonicalSections.filter(canonical => canonical.paths.includes(itemPath));
        if (!matching.some(canonical => canonical.id === section.id)) {
          mismatches.push(`${section.id}:${itemPath}`);
        }
      }
    }
    expect(mismatches).toEqual([]);
  });

  test('adminOnly route guards and sidebar role metadata are identical', () => {
    const actualPaths = new Set([
      ...layoutSections('tenantNavSections').flatMap(section => section.paths),
      ...layoutSections('restoNavSections').flatMap(section => section.paths),
    ]);
    const mismatches = [];
    for (const itemPath of actualPaths) {
      const routeAdminOnly = adminOnlyRoutes.has(itemPath);
      const navAdminOnly = defaultMenuSections.some(section =>
        section.items.some(item => item.path === itemPath && item.minRole === 'admin')
      );
      if (routeAdminOnly !== navAdminOnly) mismatches.push(itemPath);
    }
    expect(mismatches).toEqual([]);
  });

  test('restaurant-only additions do not widen the general cashier baseline', () => {
    const generalCashierPaths = defaultMenuSections.flatMap(section =>
      section.items.filter(item => item.minRole === 'cashier').map(item => item.path)
    );
    expect(generalCashierPaths).toHaveLength(8);
    expect(generalCashierPaths).not.toContain('/restaurant-pos');
    expect(generalCashierPaths).not.toContain('/kitchen');
  });
});
