// Loads the Mol* viewer once (its script and its style sheet), for the pages that show a structure.
let loading = null;

export function loadMolstar(urls) {
  if (!loading) {
    loading = new Promise((resolve, reject) => {
      const css = document.createElement('link');
      css.rel = 'stylesheet';
      css.href = urls.css;
      document.head.append(css);
      const script = document.createElement('script');
      script.src = urls.js;
      script.onload = () => resolve(window.molstar);
      script.onerror = () => reject(new Error('Mol* could not be loaded. On the server, run:  nanoflipper fetch-viewer'));
      document.head.append(script);
    });
  }
  return loading;
}

/** A viewer without its panels, in the element with this id. ``more`` changes some of its options. */
export async function createViewer(urls, elementId, more = {}) {
  const molstar = await loadMolstar(urls);
  return molstar.Viewer.create(elementId, {
    layoutIsExpanded: false, layoutShowControls: false, layoutShowSequence: false, layoutShowLog: false,
    layoutShowLeftPanel: false, viewportShowExpand: false, viewportShowSelectionMode: false, viewportShowAnimation: false,
    collapseLeftPanel: true, ...more,
  });
}
