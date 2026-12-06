-- Probe FEMM's constitutive laws: element-wise (unsmoothed) B and H in a heavily saturated
-- thin 1018 sheet and inside an NdFeB 52 MGOe magnet.  Output: r04_bh_probe.csv
OUT = "C:/anvil_femm/r04_bh_probe.csv"
function log(s) appendto(OUT) write(s.."\n") writeto() end
newdocument(0)
mi_probdef(0, "millimeters", "planar", 1e-8, 50.8, 30)
mi_getmaterial("Air") mi_getmaterial("NdFeB 52 MGOe") mi_getmaterial("1018 Steel")
mi_drawrectangle(-60, -0.5, 60, 0)
mi_addblocklabel(0, -0.25) mi_selectlabel(0, -0.25)
mi_setblockprop("1018 Steel", 0, 0.1, "<None>", 0, 1, 0) mi_clearselected()
mi_drawrectangle(-12.7, 0.2, 12.7, 12.9)
mi_addblocklabel(0, 6) mi_selectlabel(0, 6)
mi_setblockprop("NdFeB 52 MGOe", 0, 0.5, "<None>", 60, 2, 0) mi_clearselected()
mi_drawrectangle(-90, -30, 90, 40)
mi_addblocklabel(80, -20) mi_selectlabel(80, -20)
mi_setblockprop("Air", 0, 1.0, "<None>", 0, 4, 0) mi_clearselected()
mi_addblocklabel(0, 300) mi_selectlabel(0, 300)
mi_setblockprop("Air", 1, 0, "<None>", 0, 5, 0) mi_clearselected()
mi_makeABC(7, 400, 0, 5, 0)
mi_saveas("C:/anvil_femm/_probe.fem")
mi_analyze(1)
mi_loadsolution()
mo_smooth("off")
log("region,x,y,B1,B2,H1,H2")
x = -59
while x <= 59 do
  y = -0.45
  while y < 0 do
    A, B1, B2, Sig, E, H1, H2 = mo_getpointvalues(x, y)
    log("steel,"..x..","..y..","..B1..","..B2..","..H1..","..H2)
    y = y + 0.1
  end
  x = x + 0.37
end
x = -12.5
while x <= 12.5 do
  y = 0.35
  while y < 12.9 do
    A, B1, B2, Sig, E, H1, H2 = mo_getpointvalues(x, y)
    log("magnet,"..x..","..y..","..B1..","..B2..","..H1..","..H2)
    y = y + 0.83
  end
  x = x + 0.77
end
log("DONE")
quit()
