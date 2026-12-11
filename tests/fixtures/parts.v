module parts(clk, rst, a, q, bit, swapped);
  input clk;
  input rst;
  input [7:0] a;
  output reg [7:0] q;
  output reg bit;
  output [11:0] swapped;
  reg [7:0] half;
  always @(posedge clk or posedge rst) begin
    if (rst) begin
      q <= 8'd0;
      bit <= 1'b0;
      half <= 8'h5A;
    end else begin
      q[3:0] <= a[3:0];
      q[7:4] <= q[3:0];
      bit <= a[7];
      half <= {half[3:0], half[7:4]};
    end
  end
  assign swapped = {q[3:0], half[7:0]};
endmodule
