function makeTracker() {
  return { hits: 0 };
}

const tracker = /*#__PURE__*/ makeTracker();

export const trackerHits = tracker.hits;
