import { instancesListFeature } from "./instances-list.reducer";

export const {
  selectInstances,
  selectLoadFailed: selectInstancesLoadFailed,
  selectLoading: selectInstancesListLoading,
  selectCreating: selectInstancesCreating,
  selectCreateError: selectInstancesCreateError,
} = instancesListFeature;
