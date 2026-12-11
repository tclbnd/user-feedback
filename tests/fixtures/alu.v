module alu(clk, rst, a, b, sel, valid, y, flags, mixed);
  input clk;
  input rst;
  input [7:0] a, b;
  input [2:0] sel;
  input valid;
  output reg [15:0] y;
  output [7:0] flags;
  output [11:0] mixed;
  localparam WIDTH = 8;
  localparam MASK = 8'hA5;
  wire [7:0] inv;
  wire [15:0] wide;
  assign inv = ~a;
  assign wide = {8'd0, b} << 3;
  assign mixed = {a[3:0], b[7:4], 4'b0000};
  assign flags = {a[7], b[7], a[0], b[0], valid, sel[2], sel[0], 1'b1};
  always @(*) begin
    case (sel)
      3'd0: y = {8'd0, a} + {8'd0, b};
      3'd1: y = {8'd0, a} - {8'd0, b};
      3'd2: y = {8'd0, a & MASK};
      3'd3: y = {8'd0, a | inv};
      3'd4: y = wide;
      3'd5: y = {8'd0, (a < b) ? a : b};
      3'd6: y = {8'd0, a ^ b};
      default: y = 16'hFFFF;
    endcase
  end
endmodule
