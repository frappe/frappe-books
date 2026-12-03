import { getSchema } from 'src/frappe/registry';
import NotFound from 'src/pages/NotFound.vue';
import type { RouteLocationNormalizedLoaded } from 'vue-router';

/** The route's page, or Not Found when it names no Books schema, like /list/GeneralLedger. */
export function getRoutePage<T>(
  route: Pick<RouteLocationNormalizedLoaded, 'params'>,
  page: T
): T | typeof NotFound {
  const { schemaName } = route.params;
  return typeof schemaName === 'string' && !getSchema(schemaName)
    ? NotFound
    : page;
}
