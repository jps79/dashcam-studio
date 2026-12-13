use serde_json::{json, Value};

pub const ADAPTER: &str = "kenwood-drv-n520";

fn coordinate(
    raw: &str,
    hemisphere: &str,
    positive: &str,
    negative: &str,
    limit: f64,
) -> Option<f64> {
    let n = raw.parse::<f64>().ok()?;
    let degrees = (n / 100.).floor();
    let minutes = n - degrees * 100.;
    let value = degrees + minutes / 60.;
    if !value.is_finite() || !(0.0..60.0).contains(&minutes) || !(0.0..=limit).contains(&value) {
        return None;
    }
    if hemisphere == positive {
        Some(value)
    } else if hemisphere == negative {
        Some(-value)
    } else {
        None
    }
}

pub fn parse(raw: &[u8], duration: i64) -> Value {
    let mut gps = Vec::new();
    let mut accel = Vec::new();
    let mut block = -1;
    let mut slot = 0;
    for line in String::from_utf8_lossy(raw).lines() {
        let (body, crc) = line.split_once('*').unwrap_or((line, ""));
        let fields: Vec<_> = body.split(',').collect();
        match fields[0] {
            "$GPRMC" => {
                block += 1;
                slot = 0;
                let ms = block * 500;
                if ms >= duration {
                    continue;
                }
                let mut fix = json!({"ms":ms,"fix":false});
                let sum = body.as_bytes()[1..].iter().fold(0, |acc, b| acc ^ b);
                if fields.len() >= 10
                    && fields[2] == "A"
                    && crc.len() == 2
                    && u8::from_str_radix(crc, 16) == Ok(sum)
                {
                    if let (Some(lat), Some(lon)) = (
                        coordinate(fields[3], fields[4], "N", "S", 90.),
                        coordinate(fields[5], fields[6], "E", "W", 180.),
                    ) {
                        let speed = fields[7]
                            .parse::<f64>()
                            .ok()
                            .filter(|v| v.is_finite() && *v >= 0.)
                            .map(|v| v * 1.852);
                        fix = json!({"ms":ms,"fix":true,"latitude":lat,"longitude":lon,"speed_kmh":speed,"utc_time":fields[1],"utc_date":fields[9]});
                    }
                }
                gps.push(fix);
            }
            "$GSENS" if block >= 0 => {
                let ms = block * 500 + slot * 100;
                slot += 1;
                if ms >= duration || slot > 5 || fields.len() != 4 {
                    continue;
                }
                if let Ok(channels) = fields[1..]
                    .iter()
                    .map(|n| n.parse::<f64>())
                    .collect::<Result<Vec<_>, _>>()
                {
                    if channels.iter().all(|n| n.is_finite()) {
                        accel.push(json!({"ms":ms,"channels":channels}));
                    }
                }
            }
            _ => {}
        }
    }
    json!({"schema":1,"adapter":ADAPTER,"timing":"estimated-record-order","sensor_units":null,"gps":gps,"acceleration":accel})
}

#[cfg(test)]
mod tests {
    #[test]
    fn checks_fix_and_sensor_time() {
        let result=super::parse(b"$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A\n$GSENS,1,2,-3\n$GPRMC,invalid\n",1000);
        assert_eq!(result["gps"][0]["fix"], true);
        assert_eq!(result["gps"][1]["fix"], false);
        assert_eq!(result["acceleration"][0]["ms"], 0);
    }
}
