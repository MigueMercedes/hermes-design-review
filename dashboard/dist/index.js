// The artifacts plugin has no classic-dashboard tab (manifest tab.hidden): its dashboard/ folder only
// mounts the backend routes (plugin_api.py) for the Design page in the Webapp. The classic dashboard
// still loads every manifest's entry script, so this one registers an empty component to avoid a 404
// (LOAD_FAILED) and a NO_REGISTER error. The plugin name comes from the script tag, so a rename needs
// no change here.
;(function () {
  var script = document.currentScript
  var name = script && script.getAttribute('data-hermes-plugin')
  var sdk = window.__HERMES_PLUGINS__
  if (name && sdk && typeof sdk.register === 'function') {
    sdk.register(name, function () {
      return null
    })
  }
})()
