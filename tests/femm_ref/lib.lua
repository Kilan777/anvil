-- Anvil FEMM reference library (FEMM 4.2, Lua 4.0: no '#', no math.*)
-- Simple reference geometries with a mesh-scale knob, so a mesh-converged FEMM number can be had.
-- Results are appended to OUT (CSV).

OUT = "C:/anvil_femm/results.csv"

function log(s)
  appendto(OUT)
  write(s.."\n")
  writeto()
end

function mod2(k)
  local q = k
  while q >= 2 do q = q - 2 end
  return q
end


-- Linear materials for an all-linear check (no B-H curves anywhere)
MU0 = 1.2566370614359173e-6
function add_linear_materials()
  -- linear magnet with the same Br (1.478 T) and recoil mu_r (1.05) as NdFeB 52 MGOe's straight part
  mi_addmaterial("LinMag", 1.05, 1.05, 1.478/(MU0*1.05), 0, 0, 0, 0, 1, 0, 0, 0, 0, 0)
  mi_addmaterial("LinSteel", 1000, 1000, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0)
end

-- single 25.4 x 12.7 magnet (magnetised +y) at gap g over a thick plate (planar, depth 50.8)
function single_plate(label, g, tp, ms, mag, steel)
  newdocument(0)
  mi_probdef(0, "millimeters", "planar", 1e-8, 50.8, 30)
  mi_getmaterial("Air")
  if mag == "NdFeB 52 MGOe" then mi_getmaterial(mag) end
  if steel == "1018 Steel" then mi_getmaterial(steel) end
  if mag == "LinMag" then add_linear_materials() end
  local pw = 100
  mi_drawrectangle(-pw, -tp, pw, 0)
  mi_addblocklabel(0, -tp/2)
  mi_selectlabel(0, -tp/2)
  mi_setblockprop(steel, 0, 0.5*ms, "<None>", 0, 1, 0)
  mi_clearselected()
  mi_drawrectangle(-12.7, g, 12.7, g + 12.7)
  mi_addblocklabel(0, g + 6.35)
  mi_selectlabel(0, g + 6.35)
  mi_setblockprop(mag, 0, 1.0*ms, "<None>", 90, 2, 0)
  mi_clearselected()
  local bh = pw + 25
  mi_drawrectangle(-bh, -tp - 30, bh, g + 12.7 + 30)
  mi_addblocklabel(bh - 5, -tp - 5)
  mi_selectlabel(bh - 5, -tp - 5)
  mi_setblockprop("Air", 0, 1.0*ms, "<None>", 0, 4, 0)
  mi_clearselected()
  local R = 6*bh
  local yc = (g + 12.7 - tp)/2
  mi_addblocklabel(0, yc + 0.75*R)
  mi_selectlabel(0, yc + 0.75*R)
  mi_setblockprop("Air", 1, 0, "<None>", 0, 5, 0)
  mi_clearselected()
  mi_makeABC(7, R, 0, yc, 0)
  mi_saveas("C:/anvil_femm/_tmp.fem")
  mi_analyze(1)
  mi_loadsolution()
  mo_groupselectblock(1)
  local fx = mo_blockintegral(18)
  local fy = mo_blockintegral(19)
  mo_clearblock()
  mo_groupselectblock(2)
  local mfy = mo_blockintegral(19)
  mo_clearblock()
  log(label..","..g..","..tp..","..ms..","..mag..","..steel..","..fx..","..fy..","..mfy..","..mo_numnodes())
  mo_close()
  mi_close()
end

-- axisymmetric: cylinder magnet radius rm, height hm (magnetised +z) at gap g above a disk radius rd, thickness td
function axi_disk(label, rm, hm, g, rd, td, ms, mag, steel)
  newdocument(0)
  mi_probdef(0, "millimeters", "axi", 1e-8, 0, 30)
  mi_getmaterial("Air")
  if mag == "NdFeB 52 MGOe" then mi_getmaterial(mag) end
  if steel == "1018 Steel" then mi_getmaterial(steel) end
  if mag == "LinMag" then add_linear_materials() end
  mi_drawrectangle(0, -td, rd, 0)
  mi_addblocklabel(rd/2, -td/2)
  mi_selectlabel(rd/2, -td/2)
  mi_setblockprop(steel, 0, 0.5*ms, "<None>", 0, 1, 0)
  mi_clearselected()
  mi_drawrectangle(0, g, rm, g + hm)
  mi_addblocklabel(rm/2, g + hm/2)
  mi_selectlabel(rm/2, g + hm/2)
  mi_setblockprop(mag, 0, 0.75*ms, "<None>", 90, 2, 0)
  mi_clearselected()
  local bw = rd + 20
  mi_drawrectangle(0, -td - 20, bw, g + hm + 20)
  mi_addblocklabel(bw - 5, -td - 5)
  mi_selectlabel(bw - 5, -td - 5)
  mi_setblockprop("Air", 0, 1.0*ms, "<None>", 0, 4, 0)
  mi_clearselected()
  local R = 6*bw
  local yc = (g + hm - td)/2
  mi_addblocklabel(0.5*R, yc + 0.5*R)
  mi_selectlabel(0.5*R, yc + 0.5*R)
  mi_setblockprop("Air", 1, 0, "<None>", 0, 5, 0)
  mi_clearselected()
  mi_makeABC(7, R, 0, yc, 0)
  mi_saveas("C:/anvil_femm/_tmp.fem")
  mi_analyze(1)
  mi_loadsolution()
  mo_groupselectblock(1)
  local fz = mo_blockintegral(19)
  mo_clearblock()
  mo_groupselectblock(2)
  local mfz = mo_blockintegral(19)
  mo_clearblock()
  log(label..","..rm..","..hm..","..g..","..rd..","..td..","..ms..","..mag..","..steel..","..fz..","..mfz..","..mo_numnodes())
  mo_close()
  mi_close()
end
