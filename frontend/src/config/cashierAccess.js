import { defaultMenuSections } from './sidebarMenu';

// One access definition for both the route guard and the visible navigation.
// Restaurant cashiers use the restaurant screens instead of the general POS.
export const isRestaurantSector = user =>
  ['restaurant', 'pizzeria'].includes(((user && user.business_type) || '').toLowerCase());

export const getCashierHomePath = user =>
  isRestaurantSector(user) ? '/restaurant-pos' : '/pos';

export const isAdminOnlyNavPath = path =>
  defaultMenuSections.some(section =>
    section.items.some(item => item.path === path && item.minRole === 'admin')
  );

export const getCashierAllowedPaths = user => {
  const paths = defaultMenuSections.flatMap(section =>
    section.items
      .filter(item => item.minRole === 'cashier')
      .map(item => item.path)
  );
  if (isRestaurantSector(user)) {
    paths.push('/restaurant-pos', '/tables', '/kitchen', '/waiter', '/delivery');
  }
  return [...new Set(paths)];
};

export const isCashierPathAllowed = (path, user) =>
  getCashierAllowedPaths(user).some(allowedPath =>
    allowedPath === '/pos'
      ? path === '/pos' || path.startsWith('/pos/')
      : path.startsWith(allowedPath)
  );
