// Commands of the car's UNO firmware (main/main.ino, protocol in main/README.md).
// An "H" field is echoed in the reply: {H_ok} or {H_<value>}.

const move_cam_dir_2_code = {
    right: 4,
    left: 3,
}
const move_cam_servo = (dir) => ({
    N: 106,
    D1: move_cam_dir_2_code[dir],
})

const set_cam_servo = (angle) => ({
    N: 5,
    D1: 1,
    D2: angle,
})

// line sensor underneath: reply {line_<side>_<0..1023>}, dark (on the line) is about 250..850
const LINE_SIDES = ['L', 'M', 'R']
const read_line = (side) => ({
    N: 22,
    D1: LINE_SIDES.indexOf(side),
    H: `line_${side}`,
})

// reply {lifted_true} when the car is off the ground
const read_lifted = () => ({
    N: 23,
    H: 'lifted',
})

const rocker_move_dir_2_code = {
    forward: 1,
    backward: 2,
    left: 3,
    right: 4,
    leftForward: 5,
    leftBackward: 6,
    rightForward: 7,
    rightBackward: 8,
    stop: 9,
}
const rocker_move = (dir, speed) => ({
    N: 102,
    D1: rocker_move_dir_2_code[dir],
    D2: dir === 'stop' ? 0 : speed,
})

// standby: stops driving and every automatic mode
const stop_all = () => ({ N: 100 })

export {
    move_cam_servo,
    set_cam_servo,
    rocker_move,
    LINE_SIDES,
    read_line,
    read_lifted,
    stop_all,
}
