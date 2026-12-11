module t(clk, rst, a, y);
  input clk; input rst; input [3:0] a;
  output reg [3:0] y;
  reg [3:0] s;
  always @(*) begin s = ~a; end
  always @(posedge clk or posedge rst) begin
    if (rst) y <= 4'd0;
    else y <= s;
  end
endmodule
