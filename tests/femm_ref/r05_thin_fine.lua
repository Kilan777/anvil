dofile("C:/anvil_femm/lib.lua")
OUT = "C:/anvil_femm/r05_thin_fine.csv"
log("label,gap,tp,ms,mag,steel,Fx_plate,Fy_plate,Fy_magnet,nodes")
single_plate("single_1018_thin", 1.0, 1.0, 0.25, "NdFeB 52 MGOe", "1018 Steel")
single_plate("single_1018_thin", 1.0, 1.0, 0.18, "NdFeB 52 MGOe", "1018 Steel")
log("DONE")
quit()
