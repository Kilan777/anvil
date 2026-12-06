// Icons for the drawing workspace: name -> SVG inner markup (24x24 viewBox, stroke = currentColor, 1.7 wide, no fill).
// To be merged into icons.js like icons_sketch.js / icons_assembly.js; drawing.js also reads this table directly.
export default {
  dwg_view: '<rect x="3.500" y="4" width="17" height="16" rx="1"/><rect x="7" y="8" width="7" height="5"/><path d="M17.500 14.500v5M15 17h5"/>',
  dwg_projected: '<rect x="3" y="8" width="7" height="8"/><rect x="15" y="8" width="6" height="8" stroke-dasharray="2 1.800"/><path d="M10.500 12h4M12.800 10.200l1.700 1.800-1.700 1.800"/>',
  dwg_section: '<rect x="4" y="5" width="16" height="14" rx="1"/><path d="M12 2.500v19" stroke-dasharray="4 1.500 1 1.500"/><path d="M12 9.500l3.500-3.500M12 13.500l7-7M12 17.500l7.500-7.500M14.500 19l5-5" stroke-width="1.100"/>',
  dwg_detail: '<rect x="3" y="11" width="9" height="9" rx="1"/><circle cx="8" cy="15" r="2.200"/><circle cx="16.500" cy="8" r="5"/><path d="M9.800 13.400l3-2.400"/>',
  dwg_dim: '<path d="M4 5v14M20 5v14"/><path d="M4 12h16"/><path d="M7 9.800L4.300 12 7 14.200M17 9.800l2.700 2.200-2.700 2.200"/>',
  dwg_callout: '<circle cx="7.500" cy="15.500" r="4"/><path d="M10.300 12.700L15 8h6"/><path d="M12.700 13.200l-2.400-.5.500-2.400"/>',
  dwg_note: '<path d="M4 19l5.500-5.500"/><path d="M4 19l.8-3.300M4 19l3.300-.8"/><path d="M9.500 13.500L13 10h8"/><path d="M14 6h7M14 14h5" opacity=".6"/>',
  dwg_cmark: '<circle cx="12" cy="12" r="6"/><path d="M12 2.500v4M12 17.500v4M2.500 12h4M17.500 12h4M10.500 12h3M12 10.500v3"/>',
  dwg_cline: '<path d="M3 12h4M9 12h1.500M12.500 12h4M18.500 12h2.500"/><path d="M5 7h14M5 17h14" opacity=".6"/>',
  dwg_bom: '<rect x="3.500" y="5" width="17" height="14" rx="1"/><path d="M3.500 9.500h17M3.500 14.200h17M8.500 5v14M16 5v14"/>',
  dwg_balloon: '<circle cx="15.500" cy="8.500" r="5"/><path d="M11.800 12L4 20"/><path d="M14.200 10.800V6.500l-1.200 1"/>',
  dwg_holes: '<rect x="3.500" y="4.500" width="17" height="15" rx="1"/><circle cx="8.500" cy="9.500" r="1.800"/><circle cx="15.500" cy="9.500" r="1.800"/><circle cx="8.500" cy="15" r="1.800"/><circle cx="15.500" cy="15" r="1.800"/>',
  dwg_sheet: '<path d="M6 3h8.500L19 7.500V21H6z"/><path d="M14.500 3v4.500H19"/><path d="M9 17h7M9 13.500h7"/>',
  dwg_titleblock: '<rect x="3.500" y="4" width="17" height="16" rx="1"/><path d="M10 20v-6h10.500M10 17h10.500M15.500 14v3"/>',
  dwg_print: '<path d="M7 9V4h10v5"/><rect x="4" y="9" width="16" height="8" rx="1.500"/><path d="M7 14h10v6H7z"/>',
  dwg_hidden: '<path d="M4 7h16v10H4z"/><path d="M9 7v10M15 7v10" stroke-dasharray="2 2"/>',
  dwg_select: '<path d="M6 4l11 8.500-4.800.9L15 19l-2.200 1-2.700-5.500L6.500 18z"/>',
};
