// Icons for modelling features: name -> SVG inner markup (24x24 viewBox, stroke = currentColor, 1.7 wide, no fill).
// Merged into icons.js; an entry here overrides one of the same name there.
export default {
  // a screw shank with slanted thread lines
  thread: '<path d="M8 3h8v15l-2 3h-4l-2-3z"/><path d="M8 7.500l8-2.500M8 11.500l8-2.500M8 15.500l8-2.500"/>',
  // a coil spring about a dashed axis
  helix: '<path d="M12 2.500v19" stroke-dasharray="1.500 2.500" opacity=".5"/><path d="M6 5.500c0-1.400 12-1.400 12 .7s-12 2.300-12 4.400 12 2.300 12 4.400-12 2.300-12 4.400c0 1.300 6 1.600 9.500 1"/>',
  // an L bracket with its triangular web
  rib: '<path d="M4 3v17h17"/><path d="M4 7l13 13"/><path d="M7 14v3h3" opacity=".55"/>',
  // a face (dashed) being crossed out
  deleteface: '<path d="M3 16l5-9h13l-5 9z" stroke-dasharray="2.200 2.200"/><path d="M9.500 9.500l5 4M14.500 9.500l-5 4"/>',
  // copies strung along a curve
  curvepattern: '<path d="M3 19C6 8 14 5 21 9" opacity=".55"/><rect x="2.500" y="14.500" width="4.500" height="4.500" rx=".8"/><rect x="8" y="7.500" width="4.500" height="4.500" rx=".8" transform="rotate(-28 10.250 9.750)"/><rect x="16" y="5.500" width="4.500" height="4.500" rx=".8" transform="rotate(18 18.250 7.750)"/>',
  // a sheet growing in thickness
  thicken: '<path d="M3 18c5-5 13-5 18 0"/><path d="M3 12.500c5-5 13-5 18 0" opacity=".55"/><path d="M3 12.500V18M21 12.500V18"/><path d="M12 8.500V3M9.800 5.200L12 3l2.200 2.200"/>',
  // a label wrapped round a cylinder
  wrap: '<ellipse cx="12" cy="5" rx="7" ry="2.500"/><path d="M5 5v14c0 1.400 3.100 2.500 7 2.500s7-1.100 7-2.500V5"/><path d="M5 10.500c2 1.600 12 1.600 14 0M5 15c2 1.600 12 1.600 14 0" opacity=".6"/><path d="M10 12.800v2.900M14 12.800v2.900" opacity=".6"/>',
  // --- surfaces
  // a sheet and its copy lifted off it
  offsetsurface: '<path d="M3 17c4-3 8-3 12 0s5 2 6 1"/><path d="M3 11c4-3 8-3 12 0s5 2 6 1" opacity=".55"/><path d="M9 14.500V8.500M7 10.300l2-1.800 2 1.800"/>',
  // a patch (hatched) closing an opening
  fill: '<path d="M4 6h16v12H4z" opacity=".55"/><path d="M8.500 9.500h7v5h-7z"/><path d="M8.500 12l2.500-2.500M10 14.500l5-5M13 14.500l2.500-2.500"/>',
  // a surface spanned between two curves, with one cross curve
  boundarysurface: '<path d="M3 7c4-4 9-4 13 0"/><path d="M8 20c4-4 9-4 13 0"/><path d="M3 7l5 13M16 7l5 13" opacity=".55"/><path d="M9.500 5.200l5 13.300" opacity=".55"/>',
  // a sheet growing past its edge
  extendsurface: '<path d="M3 8l9-3v11l-9 3z"/><path d="M12 5l8-2.500v11L12 16" stroke-dasharray="2 2.200" opacity=".6"/><path d="M13.500 10.500h5M16.500 8.500l2 2-2 2"/>',
  // two sheets stitched along a seam
  knit: '<path d="M3 6l8-2v15l-8 2z"/><path d="M13 4l8 2v15l-8-2z"/><path d="M9.500 8h5M9.500 12h5M9.500 16h5"/>',
  // open faces closing into a solid block
  enclose: '<path d="M12 3l8 4.500v9L12 21l-8-4.500v-9z"/><path d="M12 12l8-4.500M12 12v9M12 12L4 7.500" opacity=".5"/><path d="M8.500 13.500l2.500 2.500 4.500-5"/>',
  // a flat top swapped for a curved one
  replaceface: '<path d="M4 20V9M20 20V9M4 20h16"/><path d="M4 9h16" stroke-dasharray="2 2.200" opacity=".55"/><path d="M4 9c4-6 12-6 16 0"/>',
  // --- curves
  // a smooth curve through points in space
  spline3d: '<path d="M3 18C7 18 6 6 11 7s3 9 10-1"/><circle cx="3" cy="18" r="1.300"/><circle cx="11" cy="7" r="1.300"/><circle cx="21" cy="6" r="1.300"/>',
  // a curve dropped onto a surface
  projectedcurve: '<path d="M5 5c4-2 8 2 13 0"/><path d="M3 17c5-4 13-4 18 0v3H3z" opacity=".55"/><path d="M6 16c4-2.500 8 1 12-.700"/><path d="M12 7v5.500M10.300 10.800l1.700 1.700 1.700-1.700"/>',
  // the line where two sheets cross
  intersectioncurve: '<path d="M3 9l9-4 9 4-9 4z" opacity=".55"/><path d="M12 3v18" opacity=".55"/><path d="M7 4.500v15M17 4.500v15" opacity=".3"/><path d="M7.500 7l9 4" stroke-width="2.300"/>',
  // several edges joined into one path
  compositecurve: '<path d="M3 18l5-9"/><path d="M8 9c3-5 7-3 8 1"/><path d="M16 10l5 8"/><circle cx="8" cy="9" r="1.400"/><circle cx="16" cy="10" r="1.400"/>',
  // a smooth link between two edge ends
  bridgingcurve: '<path d="M3 19l5-3"/><path d="M16 6l5-3"/><path d="M8 16c5-3 3-7 8-10" stroke-dasharray="2.500 2"/><circle cx="8" cy="16" r="1.400"/><circle cx="16" cy="6" r="1.400"/>',
  // two parts held together as one entry
  compositepart: '<path d="M4 9l5-2.500 5 2.500v5l-5 2.500-5-2.500z"/><path d="M12 13.500l4-2 4 2v4l-4 2-4-2z"/><path d="M2.500 4.500h19v17h-19z" stroke-dasharray="2 2.500" opacity=".5"/>',
};
