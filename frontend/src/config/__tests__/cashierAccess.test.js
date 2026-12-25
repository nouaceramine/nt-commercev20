import {
  getCashierAllowedPaths,
  getCashierHomePath,
  isCashierPathAllowed,
  isRestaurantSector,
} from '../cashierAccess';

const retail = { role: 'cashier', business_type: 'retail' };
const restaurant = { role: 'cashier', business_type: 'restaurant' };
const pizzeria = { role: 'cashier', business_type: 'PIZZERIA' };

describe('cashier access parity', () => {
  test('general cashier keeps the canonical cashier paths only', () => {
    const paths = getCashierAllowedPaths(retail);
    expect(paths).toEqual(expect.arrayContaining([
      '/pos', '/products', '/customers', '/services/flexy',
      '/services/idoom', '/services/cards', '/services/operations', '/recharge',
    ]));
    expect(paths).toHaveLength(8);
    expect(paths).not.toContain('/restaurant-pos');
    expect(paths).not.toContain('/kitchen');
  });

  test.each([restaurant, pizzeria])('restaurant cashier receives every visible restaurant screen', user => {
    const paths = getCashierAllowedPaths(user);
    expect(paths).toEqual(expect.arrayContaining([
      '/restaurant-pos', '/tables', '/kitchen', '/waiter', '/delivery',
      '/products', '/customers', '/services/flexy',
    ]));
    expect(paths).toHaveLength(13);
    expect(isRestaurantSector(user)).toBe(true);
  });

  test('route guard accepts allowed paths and their nested routes', () => {
    expect(isCashierPathAllowed('/pos', retail)).toBe(true);
    expect(isCashierPathAllowed('/pos/offline', retail)).toBe(true);
    expect(isCashierPathAllowed('/products/test-product', restaurant)).toBe(true);
    expect(isCashierPathAllowed('/restaurant-pos', restaurant)).toBe(true);
    expect(isCashierPathAllowed('/tables/map', restaurant)).toBe(true);
  });

  test('route guard still denies unrelated and cross-sector screens', () => {
    expect(isCashierPathAllowed('/', retail)).toBe(false);
    expect(isCashierPathAllowed('/sales', retail)).toBe(false);
    expect(isCashierPathAllowed('/kitchen', retail)).toBe(false);
    expect(isCashierPathAllowed('/restaurant-pos', retail)).toBe(false);
    expect(isCashierPathAllowed('/sales', restaurant)).toBe(false);
  });

  test('cashier landing and /dashboard target the sector POS', () => {
    expect(getCashierHomePath(retail)).toBe('/pos');
    expect(getCashierHomePath(restaurant)).toBe('/restaurant-pos');
    expect(getCashierHomePath(pizzeria)).toBe('/restaurant-pos');
  });
});
