/** `localStorage` for tests over a map; Node >= 25 defines a global one that hides the one of jsdom */
export const mapStorage = (data: () => Map<string, string>, refuse: () => boolean = () => false) => ({
  get length() {
    return data().size;
  },
  key: (i: number) => [...data().keys()][i] ?? null,
  getItem: (k: string) => data().get(k) ?? null,
  setItem: (k: string, v: string) => {
    if (refuse()) throw new Error('quota');
    data().set(k, v);
  },
  removeItem: (k: string) => void data().delete(k),
  clear: () => data().clear(),
});
