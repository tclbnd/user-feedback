module sh(clk, rst, d, q);
  input clk;
  input rst;
  input [7:0] d;
  output [7:0] q;
  reg [7:0] r0;
  reg [7:0] r1;
  reg [7:0] r2;
  always @(posedge clk or posedge rst) begin
    if (rst) begin
      r0 <= 8'd0;
      r1 <= 8'd0;
      r2 <= 8'd0;
    end else begin
      r0 <= d;
      r1 <= r0;
      r2 <= r1;
    end
  end
  assign q = r2 ^ r0;
endmodule
