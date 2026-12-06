// Icons for the sheet-metal features: name -> SVG inner markup (24x24 viewBox, stroke = currentColor, 1.7 wide, no fill).
// The names are the feature type ids (anvil/features/sheetmetal.py uses them once icons.js imports this file).
export default {
  // a sheet seen from the side, bent up at one end, with its thickness
  sheet_metal: '<path d="M3 19h10a5 5 0 0 0 5-5V4"/><path d="M3 15.500h10a1.500 1.500 0 0 0 1.500-1.500V4"/><path d="M3 15.500V19M14.500 4H18"/>',
  // a wall growing up from the edge of a sheet
  sm_flange: '<path d="M3 19h10a4 4 0 0 0 4-4v-4"/><path d="M17 8.500V3M14.500 5.500L17 3l2.500 2.500"/><path d="M3 15.500h7" opacity=".55"/>',
  // an edge folded back flat on itself
  sm_hem: '<path d="M3 17h13a3.500 3.500 0 0 0 0-7H8"/><path d="M3 13.500h5" opacity=".55"/>',
  // a plate with a tab added on one edge
  sm_tab: '<path d="M4 9h5V4h6v5h5v10H4z"/><path d="M9 9h6" stroke-dasharray="1.800 1.800" opacity=".6"/>',
  // a sheet folding along a dashed line
  sm_bend: '<path d="M3 18.500h9l7.500-7.500"/><path d="M12 22v-7" stroke-dasharray="1.800 1.800" opacity=".6"/><path d="M17.500 19.500c1.800-.9 3-2.700 3.300-4.700M21.800 17.300l-1-2.600-2.600 1"/>',
  // two bend lines meeting at a corner, with a round relief there
  sm_corner: '<path d="M4 4v8.500M11.500 20H20"/><circle cx="7.500" cy="16.500" r="3.500"/><path d="M11 4v9h9" stroke-dasharray="1.800 1.800" opacity=".6"/>',
  // a plate slit from one edge
  sm_rip: '<path d="M11 5H5a1 1 0 0 0-1 1v12a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1h-6"/><path d="M11 5l1 9 1-9"/>',
  // the unfolded blank: a cross with its bend lines
  sm_flat: '<path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z"/><path d="M9 9h6v6H9z" stroke-dasharray="1.800 1.800" opacity=".6"/>',
};
