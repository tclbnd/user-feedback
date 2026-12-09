import { createHash, timingSafeEqual } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve, dirname } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
const HTML_ENTITIES = {"AElig":"Æ","AMP":"&","Aacute":"Á","Abreve":"Ă","Acirc":"Â","Acy":"А","Afr":"𝔄","Agrave":"À","Alpha":"Α","Amacr":"Ā","And":"⩓","Aogon":"Ą","Aopf":"𝔸","ApplyFunction":"⁡","Aring":"Å","Ascr":"𝒜","Assign":"≔","Atilde":"Ã","Auml":"Ä","Backslash":"∖","Barv":"⫧","Barwed":"⌆","Bcy":"Б","Because":"∵","Bernoullis":"ℬ","Beta":"Β","Bfr":"𝔅","Bopf":"𝔹","Breve":"˘","Bscr":"ℬ","Bumpeq":"≎","CHcy":"Ч","COPY":"©","Cacute":"Ć","Cap":"⋒","CapitalDifferentialD":"ⅅ","Cayleys":"ℭ","Ccaron":"Č","Ccedil":"Ç","Ccirc":"Ĉ","Cconint":"∰","Cdot":"Ċ","Cedilla":"¸","CenterDot":"·","Cfr":"ℭ","Chi":"Χ","CircleDot":"⊙","CircleMinus":"⊖","CirclePlus":"⊕","CircleTimes":"⊗","ClockwiseContourIntegral":"∲","CloseCurlyDoubleQuote":"”","CloseCurlyQuote":"’","Colon":"∷","Colone":"⩴","Congruent":"≡","Conint":"∯","ContourIntegral":"∮","Copf":"ℂ","Coproduct":"∐","CounterClockwiseContourIntegral":"∳","Cross":"⨯","Cscr":"𝒞","Cup":"⋓","CupCap":"≍","DD":"ⅅ","DDotrahd":"⤑","DJcy":"Ђ","DScy":"Ѕ","DZcy":"Џ","Dagger":"‡","Darr":"↡","Dashv":"⫤","Dcaron":"Ď","Dcy":"Д","Del":"∇","Delta":"Δ","Dfr":"𝔇","DiacriticalAcute":"´","DiacriticalDot":"˙","DiacriticalDoubleAcute":"˝","DiacriticalGrave":"`","DiacriticalTilde":"˜","Diamond":"⋄","DifferentialD":"ⅆ","Dopf":"𝔻","Dot":"¨","DotDot":"⃜","DotEqual":"≐","DoubleContourIntegral":"∯","DoubleDot":"¨","DoubleDownArrow":"⇓","DoubleLeftArrow":"⇐","DoubleLeftRightArrow":"⇔","DoubleLeftTee":"⫤","DoubleLongLeftArrow":"⟸","DoubleLongLeftRightArrow":"⟺","DoubleLongRightArrow":"⟹","DoubleRightArrow":"⇒","DoubleRightTee":"⊨","DoubleUpArrow":"⇑","DoubleUpDownArrow":"⇕","DoubleVerticalBar":"∥","DownArrow":"↓","DownArrowBar":"⤓","DownArrowUpArrow":"⇵","DownBreve":"̑","DownLeftRightVector":"⥐","DownLeftTeeVector":"⥞","DownLeftVector":"↽","DownLeftVectorBar":"⥖","DownRightTeeVector":"⥟","DownRightVector":"⇁","DownRightVectorBar":"⥗","DownTee":"⊤","DownTeeArrow":"↧","Downarrow":"⇓","Dscr":"𝒟","Dstrok":"Đ","ENG":"Ŋ","ETH":"Ð","Eacute":"É","Ecaron":"Ě","Ecirc":"Ê","Ecy":"Э","Edot":"Ė","Efr":"𝔈","Egrave":"È","Element":"∈","Emacr":"Ē","EmptySmallSquare":"◻","EmptyVerySmallSquare":"▫","Eogon":"Ę","Eopf":"𝔼","Epsilon":"Ε","Equal":"⩵","EqualTilde":"≂","Equilibrium":"⇌","Escr":"ℰ","Esim":"⩳","Eta":"Η","Euml":"Ë","Exists":"∃","ExponentialE":"ⅇ","Fcy":"Ф","Ffr":"𝔉","FilledSmallSquare":"◼","FilledVerySmallSquare":"▪","Fopf":"𝔽","ForAll":"∀","Fouriertrf":"ℱ","Fscr":"ℱ","GJcy":"Ѓ","GT":">","Gamma":"Γ","Gammad":"Ϝ","Gbreve":"Ğ","Gcedil":"Ģ","Gcirc":"Ĝ","Gcy":"Г","Gdot":"Ġ","Gfr":"𝔊","Gg":"⋙","Gopf":"𝔾","GreaterEqual":"≥","GreaterEqualLess":"⋛","GreaterFullEqual":"≧","GreaterGreater":"⪢","GreaterLess":"≷","GreaterSlantEqual":"⩾","GreaterTilde":"≳","Gscr":"𝒢","Gt":"≫","HARDcy":"Ъ","Hacek":"ˇ","Hat":"^","Hcirc":"Ĥ","Hfr":"ℌ","HilbertSpace":"ℋ","Hopf":"ℍ","HorizontalLine":"─","Hscr":"ℋ","Hstrok":"Ħ","HumpDownHump":"≎","HumpEqual":"≏","IEcy":"Е","IJlig":"Ĳ","IOcy":"Ё","Iacute":"Í","Icirc":"Î","Icy":"И","Idot":"İ","Ifr":"ℑ","Igrave":"Ì","Im":"ℑ","Imacr":"Ī","ImaginaryI":"ⅈ","Implies":"⇒","Int":"∬","Integral":"∫","Intersection":"⋂","InvisibleComma":"⁣","InvisibleTimes":"⁢","Iogon":"Į","Iopf":"𝕀","Iota":"Ι","Iscr":"ℐ","Itilde":"Ĩ","Iukcy":"І","Iuml":"Ï","Jcirc":"Ĵ","Jcy":"Й","Jfr":"𝔍","Jopf":"𝕁","Jscr":"𝒥","Jsercy":"Ј","Jukcy":"Є","KHcy":"Х","KJcy":"Ќ","Kappa":"Κ","Kcedil":"Ķ","Kcy":"К","Kfr":"𝔎","Kopf":"𝕂","Kscr":"𝒦","LJcy":"Љ","LT":"<","Lacute":"Ĺ","Lambda":"Λ","Lang":"⟪","Laplacetrf":"ℒ","Larr":"↞","Lcaron":"Ľ","Lcedil":"Ļ","Lcy":"Л","LeftAngleBracket":"⟨","LeftArrow":"←","LeftArrowBar":"⇤","LeftArrowRightArrow":"⇆","LeftCeiling":"⌈","LeftDoubleBracket":"⟦","LeftDownTeeVector":"⥡","LeftDownVector":"⇃","LeftDownVectorBar":"⥙","LeftFloor":"⌊","LeftRightArrow":"↔","LeftRightVector":"⥎","LeftTee":"⊣","LeftTeeArrow":"↤","LeftTeeVector":"⥚","LeftTriangle":"⊲","LeftTriangleBar":"⧏","LeftTriangleEqual":"⊴","LeftUpDownVector":"⥑","LeftUpTeeVector":"⥠","LeftUpVector":"↿","LeftUpVectorBar":"⥘","LeftVector":"↼","LeftVectorBar":"⥒","Leftarrow":"⇐","Leftrightarrow":"⇔","LessEqualGreater":"⋚","LessFullEqual":"≦","LessGreater":"≶","LessLess":"⪡","LessSlantEqual":"⩽","LessTilde":"≲","Lfr":"𝔏","Ll":"⋘","Lleftarrow":"⇚","Lmidot":"Ŀ","LongLeftArrow":"⟵","LongLeftRightArrow":"⟷","LongRightArrow":"⟶","Longleftarrow":"⟸","Longleftrightarrow":"⟺","Longrightarrow":"⟹","Lopf":"𝕃","LowerLeftArrow":"↙","LowerRightArrow":"↘","Lscr":"ℒ","Lsh":"↰","Lstrok":"Ł","Lt":"≪","Map":"⤅","Mcy":"М","MediumSpace":" ","Mellintrf":"ℳ","Mfr":"𝔐","MinusPlus":"∓","Mopf":"𝕄","Mscr":"ℳ","Mu":"Μ","NJcy":"Њ","Nacute":"Ń","Ncaron":"Ň","Ncedil":"Ņ","Ncy":"Н","NegativeMediumSpace":"​","NegativeThickSpace":"​","NegativeThinSpace":"​","NegativeVeryThinSpace":"​","NestedGreaterGreater":"≫","NestedLessLess":"≪","NewLine":"\n","Nfr":"𝔑","NoBreak":"⁠","NonBreakingSpace":" ","Nopf":"ℕ","Not":"⫬","NotCongruent":"≢","NotCupCap":"≭","NotDoubleVerticalBar":"∦","NotElement":"∉","NotEqual":"≠","NotEqualTilde":"≂̸","NotExists":"∄","NotGreater":"≯","NotGreaterEqual":"≱","NotGreaterFullEqual":"≧̸","NotGreaterGreater":"≫̸","NotGreaterLess":"≹","NotGreaterSlantEqual":"⩾̸","NotGreaterTilde":"≵","NotHumpDownHump":"≎̸","NotHumpEqual":"≏̸","NotLeftTriangle":"⋪","NotLeftTriangleBar":"⧏̸","NotLeftTriangleEqual":"⋬","NotLess":"≮","NotLessEqual":"≰","NotLessGreater":"≸","NotLessLess":"≪̸","NotLessSlantEqual":"⩽̸","NotLessTilde":"≴","NotNestedGreaterGreater":"⪢̸","NotNestedLessLess":"⪡̸","NotPrecedes":"⊀","NotPrecedesEqual":"⪯̸","NotPrecedesSlantEqual":"⋠","NotReverseElement":"∌","NotRightTriangle":"⋫","NotRightTriangleBar":"⧐̸","NotRightTriangleEqual":"⋭","NotSquareSubset":"⊏̸","NotSquareSubsetEqual":"⋢","NotSquareSuperset":"⊐̸","NotSquareSupersetEqual":"⋣","NotSubset":"⊂⃒","NotSubsetEqual":"⊈","NotSucceeds":"⊁","NotSucceedsEqual":"⪰̸","NotSucceedsSlantEqual":"⋡","NotSucceedsTilde":"≿̸","NotSuperset":"⊃⃒","NotSupersetEqual":"⊉","NotTilde":"≁","NotTildeEqual":"≄","NotTildeFullEqual":"≇","NotTildeTilde":"≉","NotVerticalBar":"∤","Nscr":"𝒩","Ntilde":"Ñ","Nu":"Ν","OElig":"Œ","Oacute":"Ó","Ocirc":"Ô","Ocy":"О","Odblac":"Ő","Ofr":"𝔒","Ograve":"Ò","Omacr":"Ō","Omega":"Ω","Omicron":"Ο","Oopf":"𝕆","OpenCurlyDoubleQuote":"“","OpenCurlyQuote":"‘","Or":"⩔","Oscr":"𝒪","Oslash":"Ø","Otilde":"Õ","Otimes":"⨷","Ouml":"Ö","OverBar":"‾","OverBrace":"⏞","OverBracket":"⎴","OverParenthesis":"⏜","PartialD":"∂","Pcy":"П","Pfr":"𝔓","Phi":"Φ","Pi":"Π","PlusMinus":"±","Poincareplane":"ℌ","Popf":"ℙ","Pr":"⪻","Precedes":"≺","PrecedesEqual":"⪯","PrecedesSlantEqual":"≼","PrecedesTilde":"≾","Prime":"″","Product":"∏","Proportion":"∷","Proportional":"∝","Pscr":"𝒫","Psi":"Ψ","QUOT":"\"","Qfr":"𝔔","Qopf":"ℚ","Qscr":"𝒬","RBarr":"⤐","REG":"®","Racute":"Ŕ","Rang":"⟫","Rarr":"↠","Rarrtl":"⤖","Rcaron":"Ř","Rcedil":"Ŗ","Rcy":"Р","Re":"ℜ","ReverseElement":"∋","ReverseEquilibrium":"⇋","ReverseUpEquilibrium":"⥯","Rfr":"ℜ","Rho":"Ρ","RightAngleBracket":"⟩","RightArrow":"→","RightArrowBar":"⇥","RightArrowLeftArrow":"⇄","RightCeiling":"⌉","RightDoubleBracket":"⟧","RightDownTeeVector":"⥝","RightDownVector":"⇂","RightDownVectorBar":"⥕","RightFloor":"⌋","RightTee":"⊢","RightTeeArrow":"↦","RightTeeVector":"⥛","RightTriangle":"⊳","RightTriangleBar":"⧐","RightTriangleEqual":"⊵","RightUpDownVector":"⥏","RightUpTeeVector":"⥜","RightUpVector":"↾","RightUpVectorBar":"⥔","RightVector":"⇀","RightVectorBar":"⥓","Rightarrow":"⇒","Ropf":"ℝ","RoundImplies":"⥰","Rrightarrow":"⇛","Rscr":"ℛ","Rsh":"↱","RuleDelayed":"⧴","SHCHcy":"Щ","SHcy":"Ш","SOFTcy":"Ь","Sacute":"Ś","Sc":"⪼","Scaron":"Š","Scedil":"Ş","Scirc":"Ŝ","Scy":"С","Sfr":"𝔖","ShortDownArrow":"↓","ShortLeftArrow":"←","ShortRightArrow":"→","ShortUpArrow":"↑","Sigma":"Σ","SmallCircle":"∘","Sopf":"𝕊","Sqrt":"√","Square":"□","SquareIntersection":"⊓","SquareSubset":"⊏","SquareSubsetEqual":"⊑","SquareSuperset":"⊐","SquareSupersetEqual":"⊒","SquareUnion":"⊔","Sscr":"𝒮","Star":"⋆","Sub":"⋐","Subset":"⋐","SubsetEqual":"⊆","Succeeds":"≻","SucceedsEqual":"⪰","SucceedsSlantEqual":"≽","SucceedsTilde":"≿","SuchThat":"∋","Sum":"∑","Sup":"⋑","Superset":"⊃","SupersetEqual":"⊇","Supset":"⋑","THORN":"Þ","TRADE":"™","TSHcy":"Ћ","TScy":"Ц","Tab":"\t","Tau":"Τ","Tcaron":"Ť","Tcedil":"Ţ","Tcy":"Т","Tfr":"𝔗","Therefore":"∴","Theta":"Θ","ThickSpace":"  ","ThinSpace":" ","Tilde":"∼","TildeEqual":"≃","TildeFullEqual":"≅","TildeTilde":"≈","Topf":"𝕋","TripleDot":"⃛","Tscr":"𝒯","Tstrok":"Ŧ","Uacute":"Ú","Uarr":"↟","Uarrocir":"⥉","Ubrcy":"Ў","Ubreve":"Ŭ","Ucirc":"Û","Ucy":"У","Udblac":"Ű","Ufr":"𝔘","Ugrave":"Ù","Umacr":"Ū","UnderBar":"_","UnderBrace":"⏟","UnderBracket":"⎵","UnderParenthesis":"⏝","Union":"⋃","UnionPlus":"⊎","Uogon":"Ų","Uopf":"𝕌","UpArrow":"↑","UpArrowBar":"⤒","UpArrowDownArrow":"⇅","UpDownArrow":"↕","UpEquilibrium":"⥮","UpTee":"⊥","UpTeeArrow":"↥","Uparrow":"⇑","Updownarrow":"⇕","UpperLeftArrow":"↖","UpperRightArrow":"↗","Upsi":"ϒ","Upsilon":"Υ","Uring":"Ů","Uscr":"𝒰","Utilde":"Ũ","Uuml":"Ü","VDash":"⊫","Vbar":"⫫","Vcy":"В","Vdash":"⊩","Vdashl":"⫦","Vee":"⋁","Verbar":"‖","Vert":"‖","VerticalBar":"∣","VerticalLine":"|","VerticalSeparator":"❘","VerticalTilde":"≀","VeryThinSpace":" ","Vfr":"𝔙","Vopf":"𝕍","Vscr":"𝒱","Vvdash":"⊪","Wcirc":"Ŵ","Wedge":"⋀","Wfr":"𝔚","Wopf":"𝕎","Wscr":"𝒲","Xfr":"𝔛","Xi":"Ξ","Xopf":"𝕏","Xscr":"𝒳","YAcy":"Я","YIcy":"Ї","YUcy":"Ю","Yacute":"Ý","Ycirc":"Ŷ","Ycy":"Ы","Yfr":"𝔜","Yopf":"𝕐","Yscr":"𝒴","Yuml":"Ÿ","ZHcy":"Ж","Zacute":"Ź","Zcaron":"Ž","Zcy":"З","Zdot":"Ż","ZeroWidthSpace":"​","Zeta":"Ζ","Zfr":"ℨ","Zopf":"ℤ","Zscr":"𝒵","aacute":"á","abreve":"ă","ac":"∾","acE":"∾̳","acd":"∿","acirc":"â","acute":"´","acy":"а","aelig":"æ","af":"⁡","afr":"𝔞","agrave":"à","alefsym":"ℵ","aleph":"ℵ","alpha":"α","amacr":"ā","amalg":"⨿","amp":"&","and":"∧","andand":"⩕","andd":"⩜","andslope":"⩘","andv":"⩚","ang":"∠","ange":"⦤","angle":"∠","angmsd":"∡","angmsdaa":"⦨","angmsdab":"⦩","angmsdac":"⦪","angmsdad":"⦫","angmsdae":"⦬","angmsdaf":"⦭","angmsdag":"⦮","angmsdah":"⦯","angrt":"∟","angrtvb":"⊾","angrtvbd":"⦝","angsph":"∢","angst":"Å","angzarr":"⍼","aogon":"ą","aopf":"𝕒","ap":"≈","apE":"⩰","apacir":"⩯","ape":"≊","apid":"≋","apos":"'","approx":"≈","approxeq":"≊","aring":"å","ascr":"𝒶","ast":"*","asymp":"≈","asympeq":"≍","atilde":"ã","auml":"ä","awconint":"∳","awint":"⨑","bNot":"⫭","backcong":"≌","backepsilon":"϶","backprime":"‵","backsim":"∽","backsimeq":"⋍","barvee":"⊽","barwed":"⌅","barwedge":"⌅","bbrk":"⎵","bbrktbrk":"⎶","bcong":"≌","bcy":"б","bdquo":"„","becaus":"∵","because":"∵","bemptyv":"⦰","bepsi":"϶","bernou":"ℬ","beta":"β","beth":"ℶ","between":"≬","bfr":"𝔟","bigcap":"⋂","bigcirc":"◯","bigcup":"⋃","bigodot":"⨀","bigoplus":"⨁","bigotimes":"⨂","bigsqcup":"⨆","bigstar":"★","bigtriangledown":"▽","bigtriangleup":"△","biguplus":"⨄","bigvee":"⋁","bigwedge":"⋀","bkarow":"⤍","blacklozenge":"⧫","blacksquare":"▪","blacktriangle":"▴","blacktriangledown":"▾","blacktriangleleft":"◂","blacktriangleright":"▸","blank":"␣","blk12":"▒","blk14":"░","blk34":"▓","block":"█","bne":"=⃥","bnequiv":"≡⃥","bnot":"⌐","bopf":"𝕓","bot":"⊥","bottom":"⊥","bowtie":"⋈","boxDL":"╗","boxDR":"╔","boxDl":"╖","boxDr":"╓","boxH":"═","boxHD":"╦","boxHU":"╩","boxHd":"╤","boxHu":"╧","boxUL":"╝","boxUR":"╚","boxUl":"╜","boxUr":"╙","boxV":"║","boxVH":"╬","boxVL":"╣","boxVR":"╠","boxVh":"╫","boxVl":"╢","boxVr":"╟","boxbox":"⧉","boxdL":"╕","boxdR":"╒","boxdl":"┐","boxdr":"┌","boxh":"─","boxhD":"╥","boxhU":"╨","boxhd":"┬","boxhu":"┴","boxminus":"⊟","boxplus":"⊞","boxtimes":"⊠","boxuL":"╛","boxuR":"╘","boxul":"┘","boxur":"└","boxv":"│","boxvH":"╪","boxvL":"╡","boxvR":"╞","boxvh":"┼","boxvl":"┤","boxvr":"├","bprime":"‵","breve":"˘","brvbar":"¦","bscr":"𝒷","bsemi":"⁏","bsim":"∽","bsime":"⋍","bsol":"\\","bsolb":"⧅","bsolhsub":"⟈","bull":"•","bullet":"•","bump":"≎","bumpE":"⪮","bumpe":"≏","bumpeq":"≏","cacute":"ć","cap":"∩","capand":"⩄","capbrcup":"⩉","capcap":"⩋","capcup":"⩇","capdot":"⩀","caps":"∩︀","caret":"⁁","caron":"ˇ","ccaps":"⩍","ccaron":"č","ccedil":"ç","ccirc":"ĉ","ccups":"⩌","ccupssm":"⩐","cdot":"ċ","cedil":"¸","cemptyv":"⦲","cent":"¢","centerdot":"·","cfr":"𝔠","chcy":"ч","check":"✓","checkmark":"✓","chi":"χ","cir":"○","cirE":"⧃","circ":"ˆ","circeq":"≗","circlearrowleft":"↺","circlearrowright":"↻","circledR":"®","circledS":"Ⓢ","circledast":"⊛","circledcirc":"⊚","circleddash":"⊝","cire":"≗","cirfnint":"⨐","cirmid":"⫯","cirscir":"⧂","clubs":"♣","clubsuit":"♣","colon":":","colone":"≔","coloneq":"≔","comma":",","commat":"@","comp":"∁","compfn":"∘","complement":"∁","complexes":"ℂ","cong":"≅","congdot":"⩭","conint":"∮","copf":"𝕔","coprod":"∐","copy":"©","copysr":"℗","crarr":"↵","cross":"✗","cscr":"𝒸","csub":"⫏","csube":"⫑","csup":"⫐","csupe":"⫒","ctdot":"⋯","cudarrl":"⤸","cudarrr":"⤵","cuepr":"⋞","cuesc":"⋟","cularr":"↶","cularrp":"⤽","cup":"∪","cupbrcap":"⩈","cupcap":"⩆","cupcup":"⩊","cupdot":"⊍","cupor":"⩅","cups":"∪︀","curarr":"↷","curarrm":"⤼","curlyeqprec":"⋞","curlyeqsucc":"⋟","curlyvee":"⋎","curlywedge":"⋏","curren":"¤","curvearrowleft":"↶","curvearrowright":"↷","cuvee":"⋎","cuwed":"⋏","cwconint":"∲","cwint":"∱","cylcty":"⌭","dArr":"⇓","dHar":"⥥","dagger":"†","daleth":"ℸ","darr":"↓","dash":"‐","dashv":"⊣","dbkarow":"⤏","dblac":"˝","dcaron":"ď","dcy":"д","dd":"ⅆ","ddagger":"‡","ddarr":"⇊","ddotseq":"⩷","deg":"°","delta":"δ","demptyv":"⦱","dfisht":"⥿","dfr":"𝔡","dharl":"⇃","dharr":"⇂","diam":"⋄","diamond":"⋄","diamondsuit":"♦","diams":"♦","die":"¨","digamma":"ϝ","disin":"⋲","div":"÷","divide":"÷","divideontimes":"⋇","divonx":"⋇","djcy":"ђ","dlcorn":"⌞","dlcrop":"⌍","dollar":"$","dopf":"𝕕","dot":"˙","doteq":"≐","doteqdot":"≑","dotminus":"∸","dotplus":"∔","dotsquare":"⊡","doublebarwedge":"⌆","downarrow":"↓","downdownarrows":"⇊","downharpoonleft":"⇃","downharpoonright":"⇂","drbkarow":"⤐","drcorn":"⌟","drcrop":"⌌","dscr":"𝒹","dscy":"ѕ","dsol":"⧶","dstrok":"đ","dtdot":"⋱","dtri":"▿","dtrif":"▾","duarr":"⇵","duhar":"⥯","dwangle":"⦦","dzcy":"џ","dzigrarr":"⟿","eDDot":"⩷","eDot":"≑","eacute":"é","easter":"⩮","ecaron":"ě","ecir":"≖","ecirc":"ê","ecolon":"≕","ecy":"э","edot":"ė","ee":"ⅇ","efDot":"≒","efr":"𝔢","eg":"⪚","egrave":"è","egs":"⪖","egsdot":"⪘","el":"⪙","elinters":"⏧","ell":"ℓ","els":"⪕","elsdot":"⪗","emacr":"ē","empty":"∅","emptyset":"∅","emptyv":"∅","emsp":" ","emsp13":" ","emsp14":" ","eng":"ŋ","ensp":" ","eogon":"ę","eopf":"𝕖","epar":"⋕","eparsl":"⧣","eplus":"⩱","epsi":"ε","epsilon":"ε","epsiv":"ϵ","eqcirc":"≖","eqcolon":"≕","eqsim":"≂","eqslantgtr":"⪖","eqslantless":"⪕","equals":"=","equest":"≟","equiv":"≡","equivDD":"⩸","eqvparsl":"⧥","erDot":"≓","erarr":"⥱","escr":"ℯ","esdot":"≐","esim":"≂","eta":"η","eth":"ð","euml":"ë","euro":"€","excl":"!","exist":"∃","expectation":"ℰ","exponentiale":"ⅇ","fallingdotseq":"≒","fcy":"ф","female":"♀","ffilig":"ﬃ","fflig":"ﬀ","ffllig":"ﬄ","ffr":"𝔣","filig":"ﬁ","fjlig":"fj","flat":"♭","fllig":"ﬂ","fltns":"▱","fnof":"ƒ","fopf":"𝕗","forall":"∀","fork":"⋔","forkv":"⫙","fpartint":"⨍","frac12":"½","frac13":"⅓","frac14":"¼","frac15":"⅕","frac16":"⅙","frac18":"⅛","frac23":"⅔","frac25":"⅖","frac34":"¾","frac35":"⅗","frac38":"⅜","frac45":"⅘","frac56":"⅚","frac58":"⅝","frac78":"⅞","frasl":"⁄","frown":"⌢","fscr":"𝒻","gE":"≧","gEl":"⪌","gacute":"ǵ","gamma":"γ","gammad":"ϝ","gap":"⪆","gbreve":"ğ","gcirc":"ĝ","gcy":"г","gdot":"ġ","ge":"≥","gel":"⋛","geq":"≥","geqq":"≧","geqslant":"⩾","ges":"⩾","gescc":"⪩","gesdot":"⪀","gesdoto":"⪂","gesdotol":"⪄","gesl":"⋛︀","gesles":"⪔","gfr":"𝔤","gg":"≫","ggg":"⋙","gimel":"ℷ","gjcy":"ѓ","gl":"≷","glE":"⪒","gla":"⪥","glj":"⪤","gnE":"≩","gnap":"⪊","gnapprox":"⪊","gne":"⪈","gneq":"⪈","gneqq":"≩","gnsim":"⋧","gopf":"𝕘","grave":"`","gscr":"ℊ","gsim":"≳","gsime":"⪎","gsiml":"⪐","gt":">","gtcc":"⪧","gtcir":"⩺","gtdot":"⋗","gtlPar":"⦕","gtquest":"⩼","gtrapprox":"⪆","gtrarr":"⥸","gtrdot":"⋗","gtreqless":"⋛","gtreqqless":"⪌","gtrless":"≷","gtrsim":"≳","gvertneqq":"≩︀","gvnE":"≩︀","hArr":"⇔","hairsp":" ","half":"½","hamilt":"ℋ","hardcy":"ъ","harr":"↔","harrcir":"⥈","harrw":"↭","hbar":"ℏ","hcirc":"ĥ","hearts":"♥","heartsuit":"♥","hellip":"…","hercon":"⊹","hfr":"𝔥","hksearow":"⤥","hkswarow":"⤦","hoarr":"⇿","homtht":"∻","hookleftarrow":"↩","hookrightarrow":"↪","hopf":"𝕙","horbar":"―","hscr":"𝒽","hslash":"ℏ","hstrok":"ħ","hybull":"⁃","hyphen":"‐","iacute":"í","ic":"⁣","icirc":"î","icy":"и","iecy":"е","iexcl":"¡","iff":"⇔","ifr":"𝔦","igrave":"ì","ii":"ⅈ","iiiint":"⨌","iiint":"∭","iinfin":"⧜","iiota":"℩","ijlig":"ĳ","imacr":"ī","image":"ℑ","imagline":"ℐ","imagpart":"ℑ","imath":"ı","imof":"⊷","imped":"Ƶ","in":"∈","incare":"℅","infin":"∞","infintie":"⧝","inodot":"ı","int":"∫","intcal":"⊺","integers":"ℤ","intercal":"⊺","intlarhk":"⨗","intprod":"⨼","iocy":"ё","iogon":"į","iopf":"𝕚","iota":"ι","iprod":"⨼","iquest":"¿","iscr":"𝒾","isin":"∈","isinE":"⋹","isindot":"⋵","isins":"⋴","isinsv":"⋳","isinv":"∈","it":"⁢","itilde":"ĩ","iukcy":"і","iuml":"ï","jcirc":"ĵ","jcy":"й","jfr":"𝔧","jmath":"ȷ","jopf":"𝕛","jscr":"𝒿","jsercy":"ј","jukcy":"є","kappa":"κ","kappav":"ϰ","kcedil":"ķ","kcy":"к","kfr":"𝔨","kgreen":"ĸ","khcy":"х","kjcy":"ќ","kopf":"𝕜","kscr":"𝓀","lAarr":"⇚","lArr":"⇐","lAtail":"⤛","lBarr":"⤎","lE":"≦","lEg":"⪋","lHar":"⥢","lacute":"ĺ","laemptyv":"⦴","lagran":"ℒ","lambda":"λ","lang":"⟨","langd":"⦑","langle":"⟨","lap":"⪅","laquo":"«","larr":"←","larrb":"⇤","larrbfs":"⤟","larrfs":"⤝","larrhk":"↩","larrlp":"↫","larrpl":"⤹","larrsim":"⥳","larrtl":"↢","lat":"⪫","latail":"⤙","late":"⪭","lates":"⪭︀","lbarr":"⤌","lbbrk":"❲","lbrace":"{","lbrack":"[","lbrke":"⦋","lbrksld":"⦏","lbrkslu":"⦍","lcaron":"ľ","lcedil":"ļ","lceil":"⌈","lcub":"{","lcy":"л","ldca":"⤶","ldquo":"“","ldquor":"„","ldrdhar":"⥧","ldrushar":"⥋","ldsh":"↲","le":"≤","leftarrow":"←","leftarrowtail":"↢","leftharpoondown":"↽","leftharpoonup":"↼","leftleftarrows":"⇇","leftrightarrow":"↔","leftrightarrows":"⇆","leftrightharpoons":"⇋","leftrightsquigarrow":"↭","leftthreetimes":"⋋","leg":"⋚","leq":"≤","leqq":"≦","leqslant":"⩽","les":"⩽","lescc":"⪨","lesdot":"⩿","lesdoto":"⪁","lesdotor":"⪃","lesg":"⋚︀","lesges":"⪓","lessapprox":"⪅","lessdot":"⋖","lesseqgtr":"⋚","lesseqqgtr":"⪋","lessgtr":"≶","lesssim":"≲","lfisht":"⥼","lfloor":"⌊","lfr":"𝔩","lg":"≶","lgE":"⪑","lhard":"↽","lharu":"↼","lharul":"⥪","lhblk":"▄","ljcy":"љ","ll":"≪","llarr":"⇇","llcorner":"⌞","llhard":"⥫","lltri":"◺","lmidot":"ŀ","lmoust":"⎰","lmoustache":"⎰","lnE":"≨","lnap":"⪉","lnapprox":"⪉","lne":"⪇","lneq":"⪇","lneqq":"≨","lnsim":"⋦","loang":"⟬","loarr":"⇽","lobrk":"⟦","longleftarrow":"⟵","longleftrightarrow":"⟷","longmapsto":"⟼","longrightarrow":"⟶","looparrowleft":"↫","looparrowright":"↬","lopar":"⦅","lopf":"𝕝","loplus":"⨭","lotimes":"⨴","lowast":"∗","lowbar":"_","loz":"◊","lozenge":"◊","lozf":"⧫","lpar":"(","lparlt":"⦓","lrarr":"⇆","lrcorner":"⌟","lrhar":"⇋","lrhard":"⥭","lrm":"‎","lrtri":"⊿","lsaquo":"‹","lscr":"𝓁","lsh":"↰","lsim":"≲","lsime":"⪍","lsimg":"⪏","lsqb":"[","lsquo":"‘","lsquor":"‚","lstrok":"ł","lt":"<","ltcc":"⪦","ltcir":"⩹","ltdot":"⋖","lthree":"⋋","ltimes":"⋉","ltlarr":"⥶","ltquest":"⩻","ltrPar":"⦖","ltri":"◃","ltrie":"⊴","ltrif":"◂","lurdshar":"⥊","luruhar":"⥦","lvertneqq":"≨︀","lvnE":"≨︀","mDDot":"∺","macr":"¯","male":"♂","malt":"✠","maltese":"✠","map":"↦","mapsto":"↦","mapstodown":"↧","mapstoleft":"↤","mapstoup":"↥","marker":"▮","mcomma":"⨩","mcy":"м","mdash":"—","measuredangle":"∡","mfr":"𝔪","mho":"℧","micro":"µ","mid":"∣","midast":"*","midcir":"⫰","middot":"·","minus":"−","minusb":"⊟","minusd":"∸","minusdu":"⨪","mlcp":"⫛","mldr":"…","mnplus":"∓","models":"⊧","mopf":"𝕞","mp":"∓","mscr":"𝓂","mstpos":"∾","mu":"μ","multimap":"⊸","mumap":"⊸","nGg":"⋙̸","nGt":"≫⃒","nGtv":"≫̸","nLeftarrow":"⇍","nLeftrightarrow":"⇎","nLl":"⋘̸","nLt":"≪⃒","nLtv":"≪̸","nRightarrow":"⇏","nVDash":"⊯","nVdash":"⊮","nabla":"∇","nacute":"ń","nang":"∠⃒","nap":"≉","napE":"⩰̸","napid":"≋̸","napos":"ŉ","napprox":"≉","natur":"♮","natural":"♮","naturals":"ℕ","nbsp":" ","nbump":"≎̸","nbumpe":"≏̸","ncap":"⩃","ncaron":"ň","ncedil":"ņ","ncong":"≇","ncongdot":"⩭̸","ncup":"⩂","ncy":"н","ndash":"–","ne":"≠","neArr":"⇗","nearhk":"⤤","nearr":"↗","nearrow":"↗","nedot":"≐̸","nequiv":"≢","nesear":"⤨","nesim":"≂̸","nexist":"∄","nexists":"∄","nfr":"𝔫","ngE":"≧̸","nge":"≱","ngeq":"≱","ngeqq":"≧̸","ngeqslant":"⩾̸","nges":"⩾̸","ngsim":"≵","ngt":"≯","ngtr":"≯","nhArr":"⇎","nharr":"↮","nhpar":"⫲","ni":"∋","nis":"⋼","nisd":"⋺","niv":"∋","njcy":"њ","nlArr":"⇍","nlE":"≦̸","nlarr":"↚","nldr":"‥","nle":"≰","nleftarrow":"↚","nleftrightarrow":"↮","nleq":"≰","nleqq":"≦̸","nleqslant":"⩽̸","nles":"⩽̸","nless":"≮","nlsim":"≴","nlt":"≮","nltri":"⋪","nltrie":"⋬","nmid":"∤","nopf":"𝕟","not":"¬","notin":"∉","notinE":"⋹̸","notindot":"⋵̸","notinva":"∉","notinvb":"⋷","notinvc":"⋶","notni":"∌","notniva":"∌","notnivb":"⋾","notnivc":"⋽","npar":"∦","nparallel":"∦","nparsl":"⫽⃥","npart":"∂̸","npolint":"⨔","npr":"⊀","nprcue":"⋠","npre":"⪯̸","nprec":"⊀","npreceq":"⪯̸","nrArr":"⇏","nrarr":"↛","nrarrc":"⤳̸","nrarrw":"↝̸","nrightarrow":"↛","nrtri":"⋫","nrtrie":"⋭","nsc":"⊁","nsccue":"⋡","nsce":"⪰̸","nscr":"𝓃","nshortmid":"∤","nshortparallel":"∦","nsim":"≁","nsime":"≄","nsimeq":"≄","nsmid":"∤","nspar":"∦","nsqsube":"⋢","nsqsupe":"⋣","nsub":"⊄","nsubE":"⫅̸","nsube":"⊈","nsubset":"⊂⃒","nsubseteq":"⊈","nsubseteqq":"⫅̸","nsucc":"⊁","nsucceq":"⪰̸","nsup":"⊅","nsupE":"⫆̸","nsupe":"⊉","nsupset":"⊃⃒","nsupseteq":"⊉","nsupseteqq":"⫆̸","ntgl":"≹","ntilde":"ñ","ntlg":"≸","ntriangleleft":"⋪","ntrianglelefteq":"⋬","ntriangleright":"⋫","ntrianglerighteq":"⋭","nu":"ν","num":"#","numero":"№","numsp":" ","nvDash":"⊭","nvHarr":"⤄","nvap":"≍⃒","nvdash":"⊬","nvge":"≥⃒","nvgt":">⃒","nvinfin":"⧞","nvlArr":"⤂","nvle":"≤⃒","nvlt":"<⃒","nvltrie":"⊴⃒","nvrArr":"⤃","nvrtrie":"⊵⃒","nvsim":"∼⃒","nwArr":"⇖","nwarhk":"⤣","nwarr":"↖","nwarrow":"↖","nwnear":"⤧","oS":"Ⓢ","oacute":"ó","oast":"⊛","ocir":"⊚","ocirc":"ô","ocy":"о","odash":"⊝","odblac":"ő","odiv":"⨸","odot":"⊙","odsold":"⦼","oelig":"œ","ofcir":"⦿","ofr":"𝔬","ogon":"˛","ograve":"ò","ogt":"⧁","ohbar":"⦵","ohm":"Ω","oint":"∮","olarr":"↺","olcir":"⦾","olcross":"⦻","oline":"‾","olt":"⧀","omacr":"ō","omega":"ω","omicron":"ο","omid":"⦶","ominus":"⊖","oopf":"𝕠","opar":"⦷","operp":"⦹","oplus":"⊕","or":"∨","orarr":"↻","ord":"⩝","order":"ℴ","orderof":"ℴ","ordf":"ª","ordm":"º","origof":"⊶","oror":"⩖","orslope":"⩗","orv":"⩛","oscr":"ℴ","oslash":"ø","osol":"⊘","otilde":"õ","otimes":"⊗","otimesas":"⨶","ouml":"ö","ovbar":"⌽","par":"∥","para":"¶","parallel":"∥","parsim":"⫳","parsl":"⫽","part":"∂","pcy":"п","percnt":"%","period":".","permil":"‰","perp":"⊥","pertenk":"‱","pfr":"𝔭","phi":"φ","phiv":"ϕ","phmmat":"ℳ","phone":"☎","pi":"π","pitchfork":"⋔","piv":"ϖ","planck":"ℏ","planckh":"ℎ","plankv":"ℏ","plus":"+","plusacir":"⨣","plusb":"⊞","pluscir":"⨢","plusdo":"∔","plusdu":"⨥","pluse":"⩲","plusmn":"±","plussim":"⨦","plustwo":"⨧","pm":"±","pointint":"⨕","popf":"𝕡","pound":"£","pr":"≺","prE":"⪳","prap":"⪷","prcue":"≼","pre":"⪯","prec":"≺","precapprox":"⪷","preccurlyeq":"≼","preceq":"⪯","precnapprox":"⪹","precneqq":"⪵","precnsim":"⋨","precsim":"≾","prime":"′","primes":"ℙ","prnE":"⪵","prnap":"⪹","prnsim":"⋨","prod":"∏","profalar":"⌮","profline":"⌒","profsurf":"⌓","prop":"∝","propto":"∝","prsim":"≾","prurel":"⊰","pscr":"𝓅","psi":"ψ","puncsp":" ","qfr":"𝔮","qint":"⨌","qopf":"𝕢","qprime":"⁗","qscr":"𝓆","quaternions":"ℍ","quatint":"⨖","quest":"?","questeq":"≟","quot":"\"","rAarr":"⇛","rArr":"⇒","rAtail":"⤜","rBarr":"⤏","rHar":"⥤","race":"∽̱","racute":"ŕ","radic":"√","raemptyv":"⦳","rang":"⟩","rangd":"⦒","range":"⦥","rangle":"⟩","raquo":"»","rarr":"→","rarrap":"⥵","rarrb":"⇥","rarrbfs":"⤠","rarrc":"⤳","rarrfs":"⤞","rarrhk":"↪","rarrlp":"↬","rarrpl":"⥅","rarrsim":"⥴","rarrtl":"↣","rarrw":"↝","ratail":"⤚","ratio":"∶","rationals":"ℚ","rbarr":"⤍","rbbrk":"❳","rbrace":"}","rbrack":"]","rbrke":"⦌","rbrksld":"⦎","rbrkslu":"⦐","rcaron":"ř","rcedil":"ŗ","rceil":"⌉","rcub":"}","rcy":"р","rdca":"⤷","rdldhar":"⥩","rdquo":"”","rdquor":"”","rdsh":"↳","real":"ℜ","realine":"ℛ","realpart":"ℜ","reals":"ℝ","rect":"▭","reg":"®","rfisht":"⥽","rfloor":"⌋","rfr":"𝔯","rhard":"⇁","rharu":"⇀","rharul":"⥬","rho":"ρ","rhov":"ϱ","rightarrow":"→","rightarrowtail":"↣","rightharpoondown":"⇁","rightharpoonup":"⇀","rightleftarrows":"⇄","rightleftharpoons":"⇌","rightrightarrows":"⇉","rightsquigarrow":"↝","rightthreetimes":"⋌","ring":"˚","risingdotseq":"≓","rlarr":"⇄","rlhar":"⇌","rlm":"‏","rmoust":"⎱","rmoustache":"⎱","rnmid":"⫮","roang":"⟭","roarr":"⇾","robrk":"⟧","ropar":"⦆","ropf":"𝕣","roplus":"⨮","rotimes":"⨵","rpar":")","rpargt":"⦔","rppolint":"⨒","rrarr":"⇉","rsaquo":"›","rscr":"𝓇","rsh":"↱","rsqb":"]","rsquo":"’","rsquor":"’","rthree":"⋌","rtimes":"⋊","rtri":"▹","rtrie":"⊵","rtrif":"▸","rtriltri":"⧎","ruluhar":"⥨","rx":"℞","sacute":"ś","sbquo":"‚","sc":"≻","scE":"⪴","scap":"⪸","scaron":"š","sccue":"≽","sce":"⪰","scedil":"ş","scirc":"ŝ","scnE":"⪶","scnap":"⪺","scnsim":"⋩","scpolint":"⨓","scsim":"≿","scy":"с","sdot":"⋅","sdotb":"⊡","sdote":"⩦","seArr":"⇘","searhk":"⤥","searr":"↘","searrow":"↘","sect":"§","semi":";","seswar":"⤩","setminus":"∖","setmn":"∖","sext":"✶","sfr":"𝔰","sfrown":"⌢","sharp":"♯","shchcy":"щ","shcy":"ш","shortmid":"∣","shortparallel":"∥","shy":"­","sigma":"σ","sigmaf":"ς","sigmav":"ς","sim":"∼","simdot":"⩪","sime":"≃","simeq":"≃","simg":"⪞","simgE":"⪠","siml":"⪝","simlE":"⪟","simne":"≆","simplus":"⨤","simrarr":"⥲","slarr":"←","smallsetminus":"∖","smashp":"⨳","smeparsl":"⧤","smid":"∣","smile":"⌣","smt":"⪪","smte":"⪬","smtes":"⪬︀","softcy":"ь","sol":"/","solb":"⧄","solbar":"⌿","sopf":"𝕤","spades":"♠","spadesuit":"♠","spar":"∥","sqcap":"⊓","sqcaps":"⊓︀","sqcup":"⊔","sqcups":"⊔︀","sqsub":"⊏","sqsube":"⊑","sqsubset":"⊏","sqsubseteq":"⊑","sqsup":"⊐","sqsupe":"⊒","sqsupset":"⊐","sqsupseteq":"⊒","squ":"□","square":"□","squarf":"▪","squf":"▪","srarr":"→","sscr":"𝓈","ssetmn":"∖","ssmile":"⌣","sstarf":"⋆","star":"☆","starf":"★","straightepsilon":"ϵ","straightphi":"ϕ","strns":"¯","sub":"⊂","subE":"⫅","subdot":"⪽","sube":"⊆","subedot":"⫃","submult":"⫁","subnE":"⫋","subne":"⊊","subplus":"⪿","subrarr":"⥹","subset":"⊂","subseteq":"⊆","subseteqq":"⫅","subsetneq":"⊊","subsetneqq":"⫋","subsim":"⫇","subsub":"⫕","subsup":"⫓","succ":"≻","succapprox":"⪸","succcurlyeq":"≽","succeq":"⪰","succnapprox":"⪺","succneqq":"⪶","succnsim":"⋩","succsim":"≿","sum":"∑","sung":"♪","sup":"⊃","sup1":"¹","sup2":"²","sup3":"³","supE":"⫆","supdot":"⪾","supdsub":"⫘","supe":"⊇","supedot":"⫄","suphsol":"⟉","suphsub":"⫗","suplarr":"⥻","supmult":"⫂","supnE":"⫌","supne":"⊋","supplus":"⫀","supset":"⊃","supseteq":"⊇","supseteqq":"⫆","supsetneq":"⊋","supsetneqq":"⫌","supsim":"⫈","supsub":"⫔","supsup":"⫖","swArr":"⇙","swarhk":"⤦","swarr":"↙","swarrow":"↙","swnwar":"⤪","szlig":"ß","target":"⌖","tau":"τ","tbrk":"⎴","tcaron":"ť","tcedil":"ţ","tcy":"т","tdot":"⃛","telrec":"⌕","tfr":"𝔱","there4":"∴","therefore":"∴","theta":"θ","thetasym":"ϑ","thetav":"ϑ","thickapprox":"≈","thicksim":"∼","thinsp":" ","thkap":"≈","thksim":"∼","thorn":"þ","tilde":"˜","times":"×","timesb":"⊠","timesbar":"⨱","timesd":"⨰","tint":"∭","toea":"⤨","top":"⊤","topbot":"⌶","topcir":"⫱","topf":"𝕥","topfork":"⫚","tosa":"⤩","tprime":"‴","trade":"™","triangle":"▵","triangledown":"▿","triangleleft":"◃","trianglelefteq":"⊴","triangleq":"≜","triangleright":"▹","trianglerighteq":"⊵","tridot":"◬","trie":"≜","triminus":"⨺","triplus":"⨹","trisb":"⧍","tritime":"⨻","trpezium":"⏢","tscr":"𝓉","tscy":"ц","tshcy":"ћ","tstrok":"ŧ","twixt":"≬","twoheadleftarrow":"↞","twoheadrightarrow":"↠","uArr":"⇑","uHar":"⥣","uacute":"ú","uarr":"↑","ubrcy":"ў","ubreve":"ŭ","ucirc":"û","ucy":"у","udarr":"⇅","udblac":"ű","udhar":"⥮","ufisht":"⥾","ufr":"𝔲","ugrave":"ù","uharl":"↿","uharr":"↾","uhblk":"▀","ulcorn":"⌜","ulcorner":"⌜","ulcrop":"⌏","ultri":"◸","umacr":"ū","uml":"¨","uogon":"ų","uopf":"𝕦","uparrow":"↑","updownarrow":"↕","upharpoonleft":"↿","upharpoonright":"↾","uplus":"⊎","upsi":"υ","upsih":"ϒ","upsilon":"υ","upuparrows":"⇈","urcorn":"⌝","urcorner":"⌝","urcrop":"⌎","uring":"ů","urtri":"◹","uscr":"𝓊","utdot":"⋰","utilde":"ũ","utri":"▵","utrif":"▴","uuarr":"⇈","uuml":"ü","uwangle":"⦧","vArr":"⇕","vBar":"⫨","vBarv":"⫩","vDash":"⊨","vangrt":"⦜","varepsilon":"ϵ","varkappa":"ϰ","varnothing":"∅","varphi":"ϕ","varpi":"ϖ","varpropto":"∝","varr":"↕","varrho":"ϱ","varsigma":"ς","varsubsetneq":"⊊︀","varsubsetneqq":"⫋︀","varsupsetneq":"⊋︀","varsupsetneqq":"⫌︀","vartheta":"ϑ","vartriangleleft":"⊲","vartriangleright":"⊳","vcy":"в","vdash":"⊢","vee":"∨","veebar":"⊻","veeeq":"≚","vellip":"⋮","verbar":"|","vert":"|","vfr":"𝔳","vltri":"⊲","vnsub":"⊂⃒","vnsup":"⊃⃒","vopf":"𝕧","vprop":"∝","vrtri":"⊳","vscr":"𝓋","vsubnE":"⫋︀","vsubne":"⊊︀","vsupnE":"⫌︀","vsupne":"⊋︀","vzigzag":"⦚","wcirc":"ŵ","wedbar":"⩟","wedge":"∧","wedgeq":"≙","weierp":"℘","wfr":"𝔴","wopf":"𝕨","wp":"℘","wr":"≀","wreath":"≀","wscr":"𝓌","xcap":"⋂","xcirc":"◯","xcup":"⋃","xdtri":"▽","xfr":"𝔵","xhArr":"⟺","xharr":"⟷","xi":"ξ","xlArr":"⟸","xlarr":"⟵","xmap":"⟼","xnis":"⋻","xodot":"⨀","xopf":"𝕩","xoplus":"⨁","xotime":"⨂","xrArr":"⟹","xrarr":"⟶","xscr":"𝓍","xsqcup":"⨆","xuplus":"⨄","xutri":"△","xvee":"⋁","xwedge":"⋀","yacute":"ý","yacy":"я","ycirc":"ŷ","ycy":"ы","yen":"¥","yfr":"𝔶","yicy":"ї","yopf":"𝕪","yscr":"𝓎","yucy":"ю","yuml":"ÿ","zacute":"ź","zcaron":"ž","zcy":"з","zdot":"ż","zeetrf":"ℨ","zeta":"ζ","zfr":"𝔷","zhcy":"ж","zigrarr":"⇝","zopf":"𝕫","zscr":"𝓏","zwj":"‍","zwnj":"‌"};

/* ============================== generic helpers ============================== */

const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
function cmpArray(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const c = cmpStr(a[i], b[i]);
    if (c) return c;
  }
  return a.length - b.length;
}
const isPlainObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

/* ====================== multi-round entity / percent decode ====================== */

const NUMERIC_ENTITY_RE = /&#(\d+);?|&#x([0-9a-fA-F]+);?/g;
const NAMED_ENTITY_RE = /&([a-zA-Z][a-zA-Z0-9]+);/g;
const BARE_NAMED_ENTITY_RE = /&([a-zA-Z][a-zA-Z0-9]+)(?![a-zA-Z0-9;])/g;

function decodeEntitiesOnce(s) {
  let out = s.replace(NUMERIC_ENTITY_RE, (m, dec, hex) => {
    const cp = hex !== undefined ? parseInt(hex, 16) : parseInt(dec, 10);
    if (!Number.isInteger(cp) || cp <= 0 || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) return m;
    return String.fromCodePoint(cp);
  });
  out = out.replace(NAMED_ENTITY_RE, (m, name) =>
    Object.prototype.hasOwnProperty.call(HTML_ENTITIES, name) ? HTML_ENTITIES[name] : m);
  out = out.replace(BARE_NAMED_ENTITY_RE, (m, name) =>
    Object.prototype.hasOwnProperty.call(HTML_ENTITIES, name) ? HTML_ENTITIES[name] : m);
  return out;
}

function decodeEntitiesDeep(s) {
  const original = String(s);
  if (original.indexOf('&') === -1) return original; // fast path: no entity can be present
  let cur = original;
  for (let i = 0; i < 48; i++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function percentDecodeDeep(s) {
  let cur = String(s);
  if (cur.indexOf('%') === -1) return cur; // fast path
  for (let i = 0; i < 64; i++) {
    let next;
    try {
      next = decodeURIComponent(cur);
    } catch {
      next = cur.replace(/%([0-9a-fA-F]{2})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
    }
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function hasControlOrZeroWidth(s) {
  const str = String(s);
  for (let i = 0; i < str.length; i++) {
    const c = str.charCodeAt(i);
    if (c <= 0x1f || c === 0x7f) return true;
    if (c >= 0x200b && c <= 0x200f) return true;
    if (c === 0x2028 || c === 0x2029 || c === 0xfeff) return true;
    if (c >= 0x2060 && c <= 0x2064) return true;
  }
  return false;
}
const CTRL_ZW_RE = { test: (s) => hasControlOrZeroWidth(s) };

function hasDotDotSegment(p) {
  const segs = p.split('/');
  for (const seg of segs) if (seg === '.' || seg === '..') return true;
  return false;
}

function containsTraversalSegments(p) {
  if (p.indexOf('\\') !== -1) return true;
  if (p.indexOf('%') === -1) return hasDotDotSegment(p); // no encoded variants possible
  const dec = percentDecodeDeep(p);
  if (dec.indexOf('\\') !== -1) return true;
  return hasDotDotSegment(dec);
}

/* ============================ endpoint address policy ============================ */

const IPV4_SPECIAL_RANGES = [
  [0x00000000, 0x00ffffff], // 0.0.0.0/8  (zero / "this network")
  [0x0a000000, 0x0affffff], // 10.0.0.0/8 private
  [0x64400000, 0x647fffff], // 100.64.0.0/10 CGNAT
  [0x7f000000, 0x7fffffff], // 127.0.0.0/8 loopback
  [0xa9fe0000, 0xa9feffff], // 169.254.0.0/16 link-local
  [0xac100000, 0xac1fffff], // 172.16.0.0/12 private
  [0xc0000000, 0xc00000ff], // 192.0.0.0/24 IETF assignments
  [0xc0000200, 0xc00002ff], // 192.0.2.0/24 TEST-NET-1
  [0xc0586300, 0xc05863ff], // 192.88.99.0/24 6to4 relay anycast
  [0xc0a80000, 0xc0a8ffff], // 192.168.0.0/16 private
  [0xc6120000, 0xc613ffff], // 198.18.0.0/15 benchmarking
  [0xc6336400, 0xc63364ff], // 198.51.100.0/24 TEST-NET-2
  [0xcb007100, 0xcb0071ff], // 203.0.113.0/24 TEST-NET-3
  [0xe0000000, 0xefffffff], // 224.0.0.0/4 multicast
  [0xf0000000, 0xffffffff], // 240.0.0.0/4 reserved + limited broadcast
];

function isPublicIPv4Int(n) {
  for (const [lo, hi] of IPV4_SPECIAL_RANGES) if (n >= lo && n <= hi) return false;
  return true;
}

function parseCanonicalIPv4(h) {
  const parts = h.split('.');
  if (parts.length !== 4) return null;
  let n = 0;
  for (const p of parts) {
    if (!/^\d{1,3}$/.test(p)) return null;
    const v = Number(p);
    if (v > 255) return null;
    n = ((n << 8) | v) >>> 0;
  }
  return n;
}

function parseIPv6ToBigInt(raw) {
  let s = String(raw).trim().replace(/^\[+/, '').replace(/\]+$/, '');
  const v4Tail = /(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})$/;
  const vm = s.match(v4Tail);
  if (vm) {
    const v4 = parseCanonicalIPv4(vm[1]);
    if (v4 === null) return null;
    const hi = (v4 >>> 16) & 0xffff;
    const lo = v4 & 0xffff;
    s = s.slice(0, vm.index) + hi.toString(16) + ':' + lo.toString(16);
  }
  let groups;
  const dc = s.indexOf('::');
  if (dc !== -1) {
    const left = s.slice(0, dc).split(':').filter(Boolean);
    const right = s.slice(dc + 2).split(':').filter(Boolean);
    const missing = 8 - left.length - right.length;
    if (missing < 0) return null;
    groups = [...left, ...Array.from({ length: missing }, () => '0'), ...right];
  } else {
    groups = s.split(':');
  }
  if (groups.length !== 8) return null;
  let n = 0n;
  for (const g of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
    n = (n << 16n) | BigInt(parseInt(g, 16));
  }
  return n;
}

function isPublicIPv6(addr) {
  const h0 = Number((addr >> 112n) & 0xffffn);
  const h1 = Number((addr >> 96n) & 0xffffn);
  // IPv4-mapped IPv6  ::ffff:0:0/96
  if ((addr >> 32n) === 0xffffn) return isPublicIPv4Int(Number(addr & 0xffffffffn) >>> 0);
  // NAT64 well-known prefix 64:ff9b::/96
  if ((addr >> 32n) === 0x0064ff9b0000000000000000n) {
    return isPublicIPv4Int(Number(addr & 0xffffffffn) >>> 0);
  }
  // 6to4  2002::/16 (embedded IPv4 in hextets 1-2)
  if (h0 === 0x2002) {
    const embedded = Number((addr >> 80n) & 0xffffffffn) >>> 0;
    return isPublicIPv4Int(embedded);
  }
  // Teredo  2001:0000::/32 (server v4 in hextets 2-3, client v4 in hextets 6-7)
  if (h0 === 0x2001 && h1 === 0x0000) {
    const server = Number((addr >> 64n) & 0xffffffffn) >>> 0;
    const client = Number(addr & 0xffffffffn) >>> 0;
    return isPublicIPv4Int(server) && isPublicIPv4Int(client);
  }
  // Global unicast 2000::/3 only.
  if ((h0 & 0xe000) !== 0x2000) return false;
  // Exclude IETF special block 2001::/23 (second hextet top 7 bits zero:
  // covers 2001:2::/48 benchmarking and 2001:10::/28 ORCHID; the Teredo
  // prefix 2001:0000::/32 was handled above).
  if (h0 === 0x2001 && (h1 & 0xfe00) === 0x0000) return false;
  // RFC 3849 documentation prefix 2001:db8::/32 (separate allocation).
  if (h0 === 0x2001 && h1 === 0x0db8) return false;
  return true;
}

function hostAllowed(hostname) {
  let h = percentDecodeDeep(hostname).toLowerCase();
  if (h.endsWith('.')) h = h.slice(0, -1);
  if (h === '') return false;
  if (/^[0-9.]+$/.test(h)) {
    const n = parseCanonicalIPv4(h);
    return n !== null && isPublicIPv4Int(n);
  }
  if (h.indexOf(':') !== -1) {
    const addr = parseIPv6ToBigInt(h);
    return addr !== null && isPublicIPv6(addr);
  }
  if (h === 'localhost' || h.endsWith('.localhost')) return false;
  if (h === 'local' || h.endsWith('.local')) return false;
  if (h === 'internal' || h.endsWith('.internal')) return false;
  if (h === 'home.arpa' || h.endsWith('.home.arpa')) return false;
  return true;
}

function httpsRawPath(raw) {
  const m = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.exec(raw);
  const rest = m ? raw.slice(m[0].length) : raw;
  const slash = rest.indexOf('/');
  if (slash === -1) return '';
  let p = rest.slice(slash);
  const cut = p.search(/[?#]/);
  if (cut !== -1) p = p.slice(0, cut);
  return p;
}

/**
 * True when the value is an accepted same-site relative path or a safe public https URL.
 * Shared by endpoint fields and sanitized HTML href/src validation.
 */
export function isSafeEndpoint(value) {
  if (typeof value !== 'string' || value.length === 0) return false;
  const s = value;
  if (s.charCodeAt(0) === 0x2f) {
    if (s.length < 2 || s.charCodeAt(1) === 0x2f) return false; // exactly one leading slash
    if (s.indexOf('\\') !== -1) return false;
    if (CTRL_ZW_RE.test(s)) return false;
    const pathPart = s.split(/[?#]/, 1)[0];
    if (pathPart.indexOf('//') !== -1) return false; // no double-slash anywhere in path
    const dec = percentDecodeDeep(pathPart); // catches encoded // and . / .. segments
    if (dec.indexOf('\\') !== -1 || dec.indexOf('//') !== -1) return false;
    return !hasDotDotSegment(dec);
  }
  if (!/^https:\/\//i.test(s)) return false;
  let u;
  try {
    u = new URL(s);
  } catch {
    return false;
  }
  if (u.protocol !== 'https:') return false;
  if (u.username !== '' || u.password !== '') return false;
  if (!hostAllowed(u.hostname)) return false;
  return !containsTraversalSegments(httpsRawPath(s));
}

/* ================================ CSS sanitizer ================================ */

const CSS_WHITELIST = new Set([
  'color', 'background-color', 'border-color', 'font-size', 'font-weight',
  'text-align', 'padding', 'margin', 'border-radius', 'line-height', 'opacity',
]);
const CSS_DANGER_RE = /url\s*\(|image-set\s*\(|expression\s*\(|behavior|-moz-binding|@import|javascript\s*:|vbscript\s*:|data\s*:|file\s*:|about\s*:|[<>\\\x00-\x1f\x7f]/i;

function stripCssComments(s) {
  let out = '';
  let i = 0;
  while (i < s.length) {
    if (s.startsWith('/*', i)) {
      const end = s.indexOf('*/', i + 2);
      if (end === -1) break; // unclosed comment swallows the rest
      i = end + 2;
      continue;
    }
    out += s[i++];
  }
  return out;
}

function decodeCssEscapes(s) {
  let out = '';
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c !== '\\') {
      out += c;
      continue;
    }
    if (i + 1 >= s.length) break; // trailing lone backslash
    const nxt = s[i + 1];
    if (/[0-9a-fA-F]/.test(nxt)) {
      let hex = '';
      let j = i + 1;
      while (j < s.length && hex.length < 6 && /[0-9a-fA-F]/.test(s[j])) {
        hex += s[j++];
      }
      out += String.fromCodePoint(parseInt(hex, 16));
      if (j < s.length && /[\t\n\f\r ]/.test(s[j])) j++; // one terminating whitespace
      i = j - 1;
    } else {
      if (nxt !== '\n' && nxt !== '\r' && nxt !== '\f') out += nxt; // backslash-newline is continuation
      i++;
    }
  }
  return out;
}

export function sanitizeCss(input) {
  let s = String(input);
  for (let i = 0; i < 8; i++) {
    const next = decodeCssEscapes(stripCssComments(s));
    if (next === s) break;
    s = next;
  }
  const kept = [];
  for (const rawDecl of s.split(';')) {
    const decl = rawDecl.trim();
    if (!decl) continue;
    const colon = decl.indexOf(':');
    if (colon === -1) continue; // at-rules / malformed chunks
    const prop = decl.slice(0, colon).trim().toLowerCase();
    if (!CSS_WHITELIST.has(prop)) continue;
    const val = decl.slice(colon + 1).trim();
    if (!val || CSS_DANGER_RE.test(val)) continue;
    kept.push(`${prop}: ${val}`);
  }
  return kept.join('; ');
}

/* ================================ HTML sanitizer ================================ */

const DANGER_TAGS = new Set([
  'script', 'style', 'textarea', 'title', 'xmp', 'noembed', 'noframes', 'plaintext',
  'svg', 'math', 'iframe', 'frame', 'frameset', 'object', 'applet', 'form', 'button',
  'select', 'template', 'noscript', 'canvas', 'audio', 'video', 'foreignobject',
]);
const RAW_TEXT_TAGS = new Set(['script', 'style', 'textarea', 'title', 'xmp', 'noembed', 'noframes', 'plaintext']);
const WHITELIST_TAGS = new Set([
  'a', 'b', 'br', 'code', 'div', 'em', 'i', 'img', 'li', 'ol', 'p', 'small',
  'span', 'strong', 'sub', 'sup', 'ul',
]);
const VOID_TAGS = new Set(['br', 'img']);
const GLOBAL_ATTRS = new Set(['class', 'lang', 'title']);
const TAG_ATTRS = { img: new Set(['alt', 'src']), a: new Set(['href']) };
const ANCHOR_RE = /^#[\w.-]+$/;

function escapeHtmlText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeHtmlAttr(s) {
  return s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function parseOpeningTag(html, i) {
  let j = i + 1;
  const nameStart = j;
  while (j < html.length && /[a-zA-Z0-9-]/.test(html[j])) j++;
  const tag = html.slice(nameStart, j).toLowerCase();
  if (!tag) return null;
  const attrs = [];
  let selfClose = false;
  while (j < html.length) {
    const c = html[j];
    if (c === '>') return { tag, attrs, selfClose, end: j + 1 };
    if (c === '/' && html[j + 1] === '>') return { tag, attrs, selfClose: true, end: j + 2 };
    if (/\s/.test(c)) { j++; continue; }
    const aStart = j;
    while (j < html.length && !/[\s=<>/]/.test(html[j])) j++;
    const name = html.slice(aStart, j).toLowerCase();
    while (j < html.length && /\s/.test(html[j])) j++;
    let value = '';
    if (html[j] === '=') {
      j++;
      while (j < html.length && /\s/.test(html[j])) j++;
      const q = html[j];
      if (q === '"' || q === "'") {
        j++;
        const vStart = j;
        while (j < html.length && html[j] !== q) j++;
        value = html.slice(vStart, j);
        if (html[j] === q) j++;
      } else {
        const vStart = j;
        while (j < html.length && !/[\s<>]/.test(html[j])) j++;
        value = html.slice(vStart, j);
      }
    }
    if (name) attrs.push([name, value]);
  }
  return null;
}

function skipMarkupDecl(html, i) {
  let j = i + 2;
  let quote = null;
  while (j < html.length) {
    const c = html[j];
    if (quote) {
      if (c === quote) quote = null;
    } else if (c === '"' || c === "'") {
      quote = c;
    } else if (c === '>') {
      return j + 1;
    }
    j++;
  }
  return html.length;
}

function parseHtmlTree(html) {
  const root = { type: 'root', children: [] };
  const stack = [root];
  let i = 0;
  const n = html.length;
  const top = () => stack[stack.length - 1];
  const addText = (s) => {
    if (!s) return;
    const t = top();
    const last = t.children[t.children.length - 1];
    if (last && last.type === 'text') last.value += s;
    else t.children.push({ type: 'text', value: s });
  };
  while (i < n) {
    if (html[i] !== '<') {
      let j = html.indexOf('<', i);
      if (j === -1) j = n;
      addText(html.slice(i, j));
      i = j;
      continue;
    }
    if (html.startsWith('<!--', i)) {
      const end = html.indexOf('-->', i + 4);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (html.startsWith('<![CDATA[', i)) {
      const end = html.indexOf(']]>', i + 9);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (html[i + 1] === '!' || html[i + 1] === '?') {
      i = skipMarkupDecl(html, i);
      continue;
    }
    if (html[i + 1] === '/') {
      const m = /^<\/\s*([a-zA-Z][a-zA-Z0-9-]*)\s*[^>]*>/i.exec(html.slice(i));
      if (!m) { addText('<'); i++; continue; }
      const tag = m[1].toLowerCase();
      for (let k = stack.length - 1; k > 0; k--) {
        if (stack[k].type === 'element' && stack[k].tag === tag) {
          stack.length = k;
          break;
        }
      }
      i += m[0].length;
      continue;
    }
    if (i + 1 < n && /[a-zA-Z]/.test(html[i + 1])) {
      const info = parseOpeningTag(html, i);
      if (!info) { addText('<'); i++; continue; }
      const el = { type: 'element', tag: info.tag, attrs: info.attrs, children: [] };
      top().children.push(el);
      i = info.end;
      if (RAW_TEXT_TAGS.has(info.tag)) {
        const closeRe = new RegExp(`</\\s*${info.tag}\\s*[^>]*>`, 'i');
        const cm = closeRe.exec(html.slice(i));
        i = cm ? i + cm.index + cm[0].length : n;
        continue; // raw subtree content is never parsed; the element itself is dropped below
      }
      if (!info.selfClose && !VOID_TAGS.has(info.tag)) stack.push(el);
      continue;
    }
    addText('<');
    i++;
  }
  return root;
}

function sanitizeHtmlTree(node, out) {
  for (const child of node.children) {
    if (child.type === 'text') {
      out.push(escapeHtmlText(child.value));
      continue;
    }
    const tag = child.tag;
    if (DANGER_TAGS.has(tag)) continue; // remove the entire dangerous subtree
    if (!WHITELIST_TAGS.has(tag)) {
      sanitizeHtmlTree(child, out); // unknown tag: unwrap, keep safe content
      continue;
    }
    const allowed = TAG_ATTRS[tag] || null;
    const keptAttrs = [];
    for (const [name, value] of child.attrs) {
      if (!GLOBAL_ATTRS.has(name) && !(allowed && allowed.has(name))) continue;
      if (name === 'href') {
        if (!ANCHOR_RE.test(value) && !isSafeEndpoint(value)) continue;
      } else if (name === 'src') {
        if (!isSafeEndpoint(value)) continue;
      }
      keptAttrs.push([name, value]);
    }
    out.push('<' + tag);
    for (const [name, value] of keptAttrs) out.push(` ${name}="${escapeHtmlAttr(value)}"`);
    out.push('>');
    if (!VOID_TAGS.has(tag)) {
      sanitizeHtmlTree(child, out);
      out.push(`</${tag}>`);
    }
  }
}

export function sanitizeHtml(s) {
  const decoded = decodeEntitiesDeep(String(s));
  const tree = parseHtmlTree(decoded);
  const out = [];
  sanitizeHtmlTree(tree, out);
  return out.join('');
}

/* ============================ rollout purification ============================ */

const PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const ENDPOINT_KEYS = new Set(['mirrorUrl', 'telemetryUrl', 'rollbackUrl']);
const HTML_KEYS = new Set(['releaseNotesHtml', 'warningBannerHtml']);
const SIGNATURE_ALGS = new Set(['ed25519', 'ecdsa-p256', 'rsa-pss-sha256']);
const HEADER_BAD_RE = /[\r\n\0]/;

function cleanDeviceHeaders(h, rem) {
  const out = {};
  const valid = [];
  for (const [k, v] of Object.entries(h)) {
    if (PROTO_KEYS.has(k)) {
      rem.keys++;
      continue;
    }
    valid.push([k, v]);
  }
  const groups = new Map();
  for (const [k] of valid) {
    const lk = k.toLowerCase();
    if (!groups.has(lk)) groups.set(lk, []);
    groups.get(lk).push(k);
  }
  const duplicateNames = new Set();
  for (const [lk, ks] of groups) if (ks.length > 1) duplicateNames.add(lk);
  for (const [k, v] of valid) {
    if (duplicateNames.has(k.toLowerCase())) {
      rem.headers++;
      continue; // every key of a case-insensitive duplicate group is dropped
    }
    if (typeof v !== 'string' || HEADER_BAD_RE.test(k) || HEADER_BAD_RE.test(v)) {
      rem.headers++;
      continue;
    }
    out[k] = v;
  }
  return out;
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map((x) => cleanNode(x, rem));
  if (!isPlainObject(v)) return v;
  const out = {};
  for (const k of Object.keys(v)) {
    if (PROTO_KEYS.has(k)) {
      rem.keys++;
      continue; // never copy prototype-pollution keys onto the fresh output object
    }
    const val = v[k];
    if (ENDPOINT_KEYS.has(k)) {
      if (isSafeEndpoint(val)) out[k] = val;
      else rem.addresses++;
    } else if (HTML_KEYS.has(k) && typeof val === 'string') {
      out[k] = sanitizeHtml(val);
    } else if (k === 'bannerCss' && typeof val === 'string') {
      out[k] = sanitizeCss(val);
    } else if (k === 'signatureAlg' && typeof val === 'string') {
      const norm = val.trim().toLowerCase();
      if (SIGNATURE_ALGS.has(norm)) out[k] = norm;
      else rem.policies++;
    } else if (k === 'deviceHeaders' && isPlainObject(val)) {
      out[k] = cleanDeviceHeaders(val, rem);
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

/* ======================= fleet duplicate builds / cycles ======================= */

export function normalizeBuildTag(tag) {
  return String(tag)
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toLowerCase();
}

function tarjanSCC(adj, nodes) {
  let seq = 0;
  const indices = new Map();
  const low = new Map();
  const onStack = new Set();
  const stack = [];
  const comps = [];
  const strong = (v) => {
    indices.set(v, seq);
    low.set(v, seq);
    seq++;
    stack.push(v);
    onStack.add(v);
    for (const w of adj.get(v) || []) {
      if (!indices.has(w)) {
        strong(w);
        low.set(v, Math.min(low.get(v), low.get(w)));
      } else if (onStack.has(w)) {
        low.set(v, Math.min(low.get(v), indices.get(w)));
      }
    }
    if (low.get(v) === indices.get(v)) {
      const comp = [];
      for (;;) {
        const w = stack.pop();
        onStack.delete(w);
        comp.push(w);
        if (w === v) break;
      }
      comps.push(comp);
    }
  };
  for (const n of nodes) if (!indices.has(n)) strong(n);
  return comps;
}

/** Kahn-style cycle test for the subgraph induced by `set`. */
function inducedHasCycle(adj, set) {
  const indeg = new Map();
  for (const v of set) indeg.set(v, 0);
  for (const v of set) {
    for (const w of adj.get(v) || []) if (set.has(w)) indeg.set(w, (indeg.get(w) || 0) + 1);
  }
  const queue = [];
  for (const [v, d] of indeg) if (d === 0) queue.push(v);
  let peeled = 0;
  while (queue.length) {
    const v = queue.pop();
    peeled++;
    for (const w of adj.get(v) || []) {
      if (!set.has(w)) continue;
      const d = indeg.get(w) - 1;
      indeg.set(w, d);
      if (d === 0) queue.push(w);
    }
  }
  return peeled < set.size;
}

/**
 * Enumerate every directed simple cycle, each rotated so its lexicographically
 * smallest node is first and closed with that node again: [min, ..., min].
 *
 * Cycles never cross strongly-connected components, so Tarjan SCC removes all
 * acyclic regions up front. Within a cyclic SCC the smallest remaining node is
 * rooted: a simple-path DFS emits every cycle through it (canonical rotation),
 * then the root is removed and the remainder is gated with a Kahn cycle test.
 * This stays near-linear on sparse graphs (e.g. a single 4000-node ring).
 */
export function enumerateSimpleCycles(graph) {
  const nodes = Array.from(graph.keys()).sort(cmpStr);
  const known = new Set(nodes);
  const adj = new Map();
  for (const u of nodes) {
    const edges = [];
    const seen = new Set();
    for (const w of graph.get(u) || []) {
      if (typeof w === 'string' && known.has(w) && !seen.has(w)) {
        seen.add(w);
        edges.push(w);
      }
    }
    adj.set(u, edges);
  }

  const cycles = [];
  const sccs = tarjanSCC(adj, nodes);
  const cyclicSccs = sccs.filter(
    (c) => c.length > 1 || (c.length === 1 && adj.get(c[0]).includes(c[0])),
  );

  for (const comp of cyclicSccs) {
    const ordered = comp.slice().sort(cmpStr);
    const remaining = new Set(ordered);
    while (remaining.size > 0) {
      if (!inducedHasCycle(adj, remaining)) break; // no cycles left in this SCC remnant
      const s = ordered.find((n) => remaining.has(n)); // smallest remaining node
      const path = [s];
      const onPath = new Set([s]);
      const dfs = (u) => {
        for (const w of adj.get(u) || []) {
          if (!remaining.has(w)) continue;
          if (w === s) {
            cycles.push([...path, s]);
          } else if (!onPath.has(w)) {
            onPath.add(w);
            path.push(w);
            dfs(w);
            path.pop();
            onPath.delete(w);
          }
        }
      };
      dfs(s);
      remaining.delete(s);
    }
  }

  cycles.sort(cmpArray);
  return cycles;
}

function buildTopology(config) {
  const channels = Array.isArray(config?.channels) ? config.channels : [];
  const fleetMap = new Map();
  channels.forEach((ch, idx) => {
    if (!isPlainObject(ch)) return;
    const fleet = ch.fleet === undefined || ch.fleet === null ? '' : String(ch.fleet);
    if (!fleetMap.has(fleet)) fleetMap.set(fleet, []);
    fleetMap.get(fleet).push({ ch, idx });
  });
  const duplicate_builds = [];
  const rollout_cycles = [];
  for (const fleet of Array.from(fleetMap.keys()).sort(cmpStr)) {
    const list = fleetMap.get(fleet);
    const tagChannels = new Map();
    for (const { ch, idx } of list) {
      const cid = typeof ch.id === 'string' ? ch.id : String(idx);
      const releases = Array.isArray(ch.releases) ? ch.releases : [];
      for (const rel of releases) {
        if (!isPlainObject(rel)) continue;
        const tag = normalizeBuildTag(rel.buildTag);
        if (!tag) continue;
        if (!tagChannels.has(tag)) tagChannels.set(tag, new Set());
        tagChannels.get(tag).add(cid);
      }
    }
    for (const [buildTag, ids] of tagChannels) {
      if (ids.size >= 2) {
        duplicate_builds.push({ fleet, buildTag, channels: Array.from(ids).sort(cmpStr) });
      }
    }
    const graph = new Map();
    const idSet = new Set();
    for (const { ch } of list) if (typeof ch.id === 'string') idSet.add(ch.id);
    for (const { ch } of list) {
      if (typeof ch.id !== 'string') continue;
      const reqs = Array.isArray(ch.requires) ? ch.requires : [];
      const edges = [];
      const seen = new Set();
      for (const r of reqs) {
        if (typeof r !== 'string' || !idSet.has(r) || seen.has(r)) continue;
        seen.add(r);
        edges.push(r);
      }
      graph.set(ch.id, edges);
    }
    for (const cycle of enumerateSimpleCycles(graph)) rollout_cycles.push({ fleet, cycle });
  }
  duplicate_builds.sort((a, b) => cmpStr(a.fleet, b.fleet) || cmpStr(a.buildTag, b.buildTag) || cmpArray(a.channels, b.channels));
  rollout_cycles.sort((a, b) => cmpStr(a.fleet, b.fleet) || cmpArray(a.cycle, b.cycle));
  return { duplicate_builds, rollout_cycles };
}

export function cleanRollout(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanNode(val, removed);
  const { duplicate_builds, rollout_cycles } = buildTopology(config);
  return { ok: true, config, removed, duplicate_builds, rollout_cycles };
}

/* ============================ bundle audit core ============================ */

const SCRIPT_EXT_RE = /\.(?:js|mjs|cjs)$/i;
const MANIFEST_NAME = 'ota-console-manifest.json';

function walkFiles(root) {
  const files = [];
  const stack = [''];
  while (stack.length) {
    const relDir = stack.pop();
    const absDir = relDir ? join(root, relDir) : root;
    let entries;
    try {
      entries = readdirSync(absDir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const rel = relDir ? `${relDir}/${ent.name}` : ent.name;
      if (ent.isDirectory()) {
        stack.push(rel);
      } else if (ent.isFile() || ent.isSymbolicLink()) {
        files.push(rel);
      }
    }
  }
  return files.sort(cmpStr);
}

/**
 * Validate a manifest-declared relative path. Returns { ok, norm } where norm is
 * the lexically normalized posix path used for disk membership / references.
 * Percent-encoded traversal and backslash separators are rejected as illegal.
 */
function validateBundlePath(p) {
  if (typeof p !== 'string' || p.length === 0) return { ok: false, norm: null };
  if (p.charCodeAt(0) === 0x2f) return { ok: false, norm: null }; // absolute
  if (p.indexOf('\\') !== -1 || p.indexOf('\0') !== -1) return { ok: false, norm: null };
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(p)) return { ok: false, norm: null }; // scheme / URL
  if (CTRL_ZW_RE.test(p)) return { ok: false, norm: null };
  // Lexically normalize posix segments; only paths that escape the bundle root
  // (or collapse to nothing) are out-of-bounds. In-root redundant segments such
  // as "js/../js/x" normalize to a safe in-root path.
  const parts = [];
  for (const seg of p.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (parts.length && parts[parts.length - 1] !== '..') parts.pop();
      else parts.push('..');
    } else {
      parts.push(seg);
    }
  }
  const norm = parts.join('/');
  if (norm === '' || norm === '..' || norm.startsWith('../')) return { ok: false, norm: null };
  return { ok: true, norm };
}

const STRONG_HASH_LEN = { sha256: 32, sha384: 48, sha512: 64 };
const WEAK_ALGS = new Set(['md2', 'md5', 'sha1']);
const STD_B64_RE = /^[A-Za-z0-9+/]+={0,2}$/;

function checkIntegrity(chunk, path, integrity, buf, issues) {
  if (typeof integrity !== 'string' || integrity.trim() === '') {
    issues.push({ chunk, path, reason: 'missing' });
    return;
  }
  const dash = integrity.indexOf('-');
  const alg = (dash === -1 ? integrity : integrity.slice(0, dash)).trim().toLowerCase();
  const b64 = dash === -1 ? '' : integrity.slice(dash + 1);
  if (WEAK_ALGS.has(alg)) {
    issues.push({ chunk, path, reason: 'weak_algorithm' });
    return;
  }
  const expectedLen = STRONG_HASH_LEN[alg];
  if (expectedLen) {
    if (b64.length === 0 || b64.length % 4 !== 0 || !STD_B64_RE.test(b64)) {
      issues.push({ chunk, path, reason: 'malformed' });
      return;
    }
    let digest;
    try {
      digest = Buffer.from(b64, 'base64');
    } catch {
      issues.push({ chunk, path, reason: 'malformed' });
      return;
    }
    if (digest.length !== expectedLen) {
      issues.push({ chunk, path, reason: 'mismatch' }); // wrong length per spec -> mismatch
      return;
    }
    const actual = createHash(alg).update(buf).digest();
    if (actual.length !== digest.length || !timingSafeEqual(actual, digest)) {
      issues.push({ chunk, path, reason: 'mismatch' });
    }
    return;
  }
  issues.push({ chunk, path, reason: 'malformed' });
}

function collectAssetPaths(assets) {
  if (assets == null) return [];
  if (Array.isArray(assets)) return assets;
  if (typeof assets === 'string') return [assets];
  if (typeof assets === 'object') return Object.values(assets);
  return [];
}

export function auditBundle(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, MANIFEST_NAME), 'utf8'));
  const chunks = isPlainObject(manifest.chunks) ? manifest.chunks : {};

  const allFiles = walkFiles(root);
  const fileSet = new Set(allFiles);
  const referenced = new Set([MANIFEST_NAME]);
  const broken_refs = [];
  const sri_issues = [];
  const graph = new Map();
  const credential_locations = [];
  const scannedScripts = new Set();
  const assetScriptRefs = [];

  // Chunk "file" scripts are already read into a Buffer for SRI, so scan their
  // content directly; asset-only scripts are read once in the final phase.
  const noteScript = (norm, sourceText) => {
    if (!SCRIPT_EXT_RE.test(norm) || scannedScripts.has(norm)) return;
    scannedScripts.add(norm);
    if (sourceText !== undefined) scanCredentials(root, norm, sourceText, credential_locations);
    else assetScriptRefs.push(norm);
  };

  for (const [id, specRaw] of Object.entries(chunks)) {
    const spec = isPlainObject(specRaw) ? specRaw : {};
    graph.set(
      id,
      Array.isArray(spec.imports) ? spec.imports.filter((x) => typeof x === 'string') : [],
    );

    if (Object.prototype.hasOwnProperty.call(spec, 'file') && spec.file != null) {
      const p = spec.file;
      const checked = validateBundlePath(p);
      if (!checked.ok) {
        broken_refs.push({ chunk: id, path: p });
      } else if (!fileSet.has(checked.norm)) {
        broken_refs.push({ chunk: id, path: p }); // missing file: no SRI report below
      } else {
        referenced.add(checked.norm);
        const buf = readFileSync(join(root, checked.norm));
        checkIntegrity(id, checked.norm, spec.integrity, buf, sri_issues);
        noteScript(checked.norm, buf.toString('utf8'));
      }
    }

    for (const asset of collectAssetPaths(spec.assets)) {
      if (typeof asset !== 'string') {
        broken_refs.push({ chunk: id, path: String(asset) });
        continue;
      }
      const checked = validateBundlePath(asset);
      if (!checked.ok) {
        broken_refs.push({ chunk: id, path: asset });
      } else if (!fileSet.has(checked.norm)) {
        broken_refs.push({ chunk: id, path: asset });
      } else {
        referenced.add(checked.norm);
        noteScript(checked.norm);
      }
    }
  }

  const module_cycles = enumerateSimpleCycles(graph).sort(cmpArray);

  const orphan_assets = allFiles.filter((f) => {
    if (f === MANIFEST_NAME) return false;
    if (f.endsWith('.map')) return false; // maps are located via sourceMappingURL directives
    return !referenced.has(f);
  });

  for (const scriptPath of assetScriptRefs) {
    let source;
    try {
      source = readFileSync(join(root, scriptPath), 'utf8');
    } catch {
      continue;
    }
    scanCredentials(root, scriptPath, source, credential_locations);
  }

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

/* ==================== SourceMap v3 reverse credential location ==================== */

const SECRET_RE = /OTA_SECRET_[A-Z0-9]{16,}/g;
const SOURCE_MAP_DIRECTIVE_RE = /sourceMappingURL\s*=\s*([^\s\r\n*]+)/g;

function lastSourceMappingUrl(source) {
  let last = null;
  let m;
  SOURCE_MAP_DIRECTIVE_RE.lastIndex = 0;
  while ((m = SOURCE_MAP_DIRECTIVE_RE.exec(source)) !== null) last = m[1];
  return last;
}

function parseDataUrlMap(url) {
  const comma = url.indexOf(',');
  if (comma === -1) return null;
  const meta = url.slice(0, comma);
  const payload = url.slice(comma + 1);
  let text;
  if (/;base64(?:;|$)/i.test(meta) || /^data:[^,]*;base64/i.test(url.slice(0, url.indexOf(',')))) {
    text = Buffer.from(payload, 'base64').toString('utf8');
  } else {
    text = decodeURIComponent(payload);
  }
  return JSON.parse(text);
}

/**
 * Resolve a sourceMappingURL value to a parsed map object. External relative
 * references are read from disk (relative to the script, then the bundle root).
 * A visited set guards against external reference cycles. Remote http(s) maps
 * are not fetched in offline audit mode.
 */
function loadSourceMap(root, scriptPath, url, visited) {
  if (typeof url !== 'string' || url === '') return null;
  const seen = visited || new Set();
  try {
    if (url.startsWith('data:')) return parseDataUrlMap(url);
    if (/^https?:\/\//i.test(url)) return null; // offline: remote maps cannot be inspected
    let ref = url;
    if (ref.startsWith('file://')) ref = fileURLToPath(ref);
    const hashIdx = ref.search(/[#?]/);
    if (hashIdx !== -1) ref = ref.slice(0, hashIdx);
    let target;
    if (ref.startsWith('/')) target = join(root, ref);
    else target = resolve(dirname(join(root, scriptPath)), ref);
    const key = resolve(target);
    if (seen.has(key)) return null; // external segment/reference cycle protection
    seen.add(key);
    return JSON.parse(readFileSync(target, 'utf8')); // missing/unreadable -> caught below
  } catch {
    return null; // malformed map / bad line isolation at load boundary
  }
}

const VLQ_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map();
for (let i = 0; i < VLQ_CHARS.length; i++) VLQ_VALUE.set(VLQ_CHARS[i], i);

function decodeVlqAt(str, pos) {
  let acc = 0;
  let shift = 0;
  while (pos < str.length) {
    const digit = VLQ_VALUE.get(str[pos++]);
    if (digit === undefined) return null;
    acc += (digit & 31) << shift;
    if ((digit & 32) === 0) break;
    shift += 5;
    if (shift > 35) return null; // absurd continuation -> bad segment
  }
  const negative = (acc & 1) === 1;
  const magnitude = acc >> 1;
  return { value: negative ? -magnitude : magnitude, pos };
}

/**
 * Decode a v3 mappings string into absolute generated-line -> segments.
 * Column state resets per generated line; source/sourceLine/sourceColumn/name
 * deltas accumulate across the whole mappings (multi-line cross-line carry).
 * Malformed segments/lines are isolated and skipped.
 */
function decodeMappings(mappings, lineOffset, colOffset) {
  const byLine = new Map();
  // Whitespace is never part of VLQ/separator syntax; strip it so mappings that
  // are spread across physical lines (or contain stray CR/LF) still decode.
  const compact = String(mappings).replace(/\s+/g, '');
  const lines = compact.split(';');
  let srcIdxState = 0;
  let srcLineState = 0;
  let srcColState = 0;
  let nameIdxState = 0;
  for (let li = 0; li < lines.length; li++) {
    const line = lines[li];
    if (line === '') continue;
    const genLine = lineOffset + li;
    let genColState = 0;
    const segments = [];
    for (const segStr of line.split(',')) {
      if (segStr === '') continue;
      try {
        let p = 0;
        const dCol = decodeVlqAt(segStr, p);
        if (!dCol) continue;
        p = dCol.pos;
        genColState += dCol.value;
        const seg = { genCol: genColState + (li === 0 ? colOffset : 0) };
        if (p < segStr.length) {
          const dSrc = decodeVlqAt(segStr, p);
          const dLine = decodeVlqAt(segStr, dSrc ? dSrc.pos : p);
          const dOrigCol = decodeVlqAt(segStr, dLine ? dLine.pos : p);
          if (!dSrc || !dLine || !dOrigCol) continue;
          p = dOrigCol.pos;
          srcIdxState += dSrc.value;
          srcLineState += dLine.value;
          srcColState += dOrigCol.value;
          seg.srcIdx = srcIdxState;
          seg.srcLine = srcLineState;
          seg.srcCol = srcColState;
          if (p < segStr.length) {
            const dName = decodeVlqAt(segStr, p);
            if (dName) {
              nameIdxState += dName.value;
              seg.nameIdx = nameIdxState;
            }
          }
        }
        segments.push(seg);
      } catch {
        // isolate a bad segment
      }
    }
    if (segments.length) {
      if (!byLine.has(genLine)) byLine.set(genLine, []);
      byLine.get(genLine).push(...segments);
    }
  }
  return byLine;
}

function buildSegmentIndex(map) {
  const byLine = new Map();
  const addUnit = (m, offLine = 0, offCol = 0) => {
    if (!isPlainObject(m) || typeof m.mappings !== 'string') return;
    const decoded = decodeMappings(m.mappings, offLine | 0, offCol | 0);
    for (const [ln, segs] of decoded) {
      for (const s of segs) {
        if (s.srcIdx !== undefined) {
          s.srcName = Array.isArray(m.sources) ? m.sources[s.srcIdx] : undefined;
          s.content = Array.isArray(m.sourcesContent) ? m.sourcesContent[s.srcIdx] : undefined;
        }
        if (!byLine.has(ln)) byLine.set(ln, []);
        byLine.get(ln).push(s);
      }
    }
  };
  if (Array.isArray(map.sections) && map.sections.length > 0) {
    for (const sec of map.sections) {
      if (!isPlainObject(sec)) continue;
      const off = isPlainObject(sec.offset) ? sec.offset : {};
      addUnit(sec.map, Number(off.line) || 0, Number(off.column) || 0);
    }
  } else {
    addUnit(map);
  }
  for (const arr of byLine.values()) arr.sort((a, b) => a.genCol - b.genCol);
  return byLine;
}

function findSegmentAt(byLine, line0, col0) {
  const arr = byLine.get(line0);
  if (!arr || arr.length === 0) return null;
  let best = null;
  for (const s of arr) {
    if (s.genCol <= col0) best = s;
    else break;
  }
  return best;
}

function lineStartOffsets(s) {
  const starts = [0];
  for (let i = 0; i < s.length; i++) if (s.charCodeAt(i) === 10) starts.push(i + 1);
  return starts;
}

function lineColFromIndex(starts, idx) {
  let lo = 0;
  let hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= idx) lo = mid;
    else hi = mid - 1;
  }
  const line0 = lo;
  return { line0, col0: idx - starts[line0], line1: line0 + 1, col1: idx - starts[line0] + 1 };
}

function confirmAtSource(seg, secret) {
  const content = seg.content;
  if (typeof content !== 'string') return false;
  const starts = lineStartOffsets(content);
  if (seg.srcLine < 0 || seg.srcLine >= starts.length) return false;
  const start = starts[seg.srcLine] + seg.srcCol;
  if (start < 0 || start + secret.length > content.length) return false;
  return content.slice(start, start + secret.length) === secret;
}

function scanCredentials(root, scriptPath, source, out) {
  const directive = lastSourceMappingUrl(source);
  const map = directive ? loadSourceMap(root, scriptPath, directive) : null;
  const index = map ? buildSegmentIndex(map) : null;
  const starts = lineStartOffsets(source);
  SECRET_RE.lastIndex = 0;
  let m;
  while ((m = SECRET_RE.exec(source)) !== null) {
    const secret = m[0];
    const pos = lineColFromIndex(starts, m.index);
    const loc = {
      file: scriptPath,
      line: pos.line1,
      column: pos.col1,
      source: null,
      source_line: null,
      source_column: null,
      confirmed: false,
    };
    if (index) {
      const seg = findSegmentAt(index, pos.line0, pos.col0);
      if (seg && seg.srcIdx !== undefined) {
        loc.source = seg.srcName ?? null;
        loc.source_line = seg.srcLine + 1;
        loc.source_column = seg.srcCol + 1;
        loc.confirmed = confirmAtSource(seg, secret);
      }
    }
    out.push(loc);
  }
}

export function benchmark(cfg, dir) {
  let src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanRollout(src);
  src = null; // release the raw config before the audit phase to keep peak RSS low
  const a = auditBundle(dir);
  return {
    ok: true, channels: (c.config.channels || []).length, removed: c.removed,
    duplicate_builds: c.duplicate_builds.length, rollout_cycles: c.rollout_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanRollout(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditBundle(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node otaguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
