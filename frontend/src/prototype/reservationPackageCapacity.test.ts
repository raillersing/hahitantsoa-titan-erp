import { expect, it } from 'vitest';
import { expandPackageDemand, findInsufficientPackageComponent } from './reservationPackageCapacity';

const packA = [{ inventory_item: 'couverts', quantity: 50 }, { inventory_item: 'verres', quantity: 2 }];
const packB = [{ inventory_item: 'couverts', quantity: 100 }, { inventory_item: 'verres', quantity: 3 }];

it('agrège quatre packs A et trois packs B sur les mêmes composants', () => {
  expect(expandPackageDemand([{ lines: packA, quantity: 4 }, { lines: packB, quantity: 3 }]))
    .toEqual([{ id: 'couverts', quantity: 500 }, { id: 'verres', quantity: 17 }]);
});

it('compte les unités individuelles et indique le composant limitant', () => {
  const demand = expandPackageDemand(
    [{ lines: packA, quantity: 4 }, { lines: packB, quantity: 2 }],
    [{ id: 'couverts', quantity: 100 }],
  );
  expect(findInsufficientPackageComponent(demand, [
    { id: 'couverts', available: 500 }, { id: 'verres', available: 14 },
  ])).toBeUndefined();
  const extra = expandPackageDemand([], [...demand, { id: 'couverts', quantity: 1 }]);
  expect(findInsufficientPackageComponent(extra, [{ id: 'couverts', available: 500 }]))
    .toEqual({ id: 'couverts', quantity: 501, available: 500 });
  expect(findInsufficientPackageComponent(demand, [{ id: 'couverts', available: 500 }]))
    .toEqual({ id: 'verres', quantity: 14, available: 0 });
});
